# /// script
# requires-python = ">=3.9"
# dependencies = ["sqlglot>=25"]
# ///
"""sqlsanity: catch SQL that runs fine and returns the wrong number.

Read-only helper for AI agents (and humans) writing SQL against a real database.
It looks at the query *and at the data* to flag silent-wrong-answer bugs:
join fan-out, NOT IN with NULLs, values that match nothing, integer division,
date bounds that drop the last day, LEFT JOINs turned into INNER JOINs...

Usage:
    sqlsanity.py schema TARGET [--tables t1,t2]
    sqlsanity.py values TARGET table.column [--like TEXT] [--top N]
    sqlsanity.py check  TARGET "SELECT ..."      (or -f query.sql, or - for stdin)
    sqlsanity.py run    TARGET "SELECT ..."  [--max-rows N]

TARGET is a SQLite file, a DuckDB file (.duckdb), a CSV/Parquet/JSON file or a
folder of them (needs `pip install duckdb`), or a postgres:// URL (needs
`pip install psycopg`). Every connection is opened read-only.

Exit code: 0 = no high-severity finding, 1 = at least one high-severity
finding, 2 = usage or SQL error.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sqlite3
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

try:
    import sqlglot
    from sqlglot import exp
    from sqlglot.optimizer.scope import Scope, traverse_scope
except ImportError:  # pragma: no cover
    sys.exit("sqlsanity needs sqlglot: pip install sqlglot  (or run with: uv run sqlsanity.py ...)")

__version__ = "0.1.0"

HIGH, WARN, INFO = "HIGH", "WARN", "INFO"
DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
HAS_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}")
INT_TYPES = ("INT", "SERIAL")
TEXT_TYPES = ("CHAR", "TEXT", "CLOB", "STRING", "VARCHAR")
FILE_SUFFIXES = {".csv": "read_csv_auto", ".tsv": "read_csv_auto", ".parquet": "read_parquet",
                 ".json": "read_json_auto", ".jsonl": "read_json_auto", ".ndjson": "read_json_auto"}


# --------------------------------------------------------------------------- database


def qi(name: str) -> str:
    """Quote an identifier (works for SQLite, DuckDB and Postgres)."""
    return '"' + name.replace('"', '""') + '"'


class DB:
    """Tiny read-only adapter over SQLite, DuckDB and Postgres."""

    def __init__(self, target: str):
        self.target = target
        self._cols: dict[str, list[dict]] = {}
        self._unique: dict[tuple, bool] = {}
        if re.match(r"^postgres(ql)?://", target):
            try:
                import psycopg  # type: ignore
            except ImportError:
                sys.exit("Postgres targets need psycopg: pip install 'psycopg[binary]'")
            self.dialect = "postgres"
            self.con = psycopg.connect(target, autocommit=True)
            self.con.execute("SET default_transaction_read_only = on")
            self.con.execute("SET statement_timeout = '30s'")
            return
        path = Path(target)
        if not path.exists():
            sys.exit(f"sqlsanity: target not found: {target}")
        if path.is_dir() or path.suffix.lower() in FILE_SUFFIXES or path.suffix.lower() == ".duckdb":
            try:
                import duckdb  # type: ignore
            except ImportError:
                sys.exit("DuckDB, CSV and Parquet targets need duckdb: pip install duckdb")
            self.dialect = "duckdb"
            if path.suffix.lower() == ".duckdb":
                self.con = duckdb.connect(str(path), read_only=True)
            else:
                self.con = duckdb.connect()
                files = sorted(p for p in path.iterdir() if p.suffix.lower() in FILE_SUFFIXES) \
                    if path.is_dir() else [path]
                for f in files:
                    reader = FILE_SUFFIXES[f.suffix.lower()]
                    lit = "'" + str(f.resolve()).replace("'", "''") + "'"
                    self.con.execute(f"CREATE VIEW {qi(f.stem)} AS SELECT * FROM {reader}({lit})")
            return
        self.dialect = "sqlite"
        self.con = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
        self._deadline = None
        self.con.set_progress_handler(
            lambda: 1 if self._deadline and time.monotonic() > self._deadline else 0, 20000)

    def probe(self, sql: str, params: tuple = (), seconds: float = 5.0):
        """A query run by the checker itself: aborted after `seconds` on SQLite."""
        if self.dialect != "sqlite":
            return self.query(sql, params)
        self._deadline = time.monotonic() + seconds
        try:
            return self.query(sql, params)
        finally:
            self._deadline = None

    # -- raw access
    def query(self, sql: str, params: tuple = ()) -> tuple[list[str], list[tuple]]:
        if self.dialect == "postgres":
            sql = sql.replace("?", "%s")
            cur = self.con.execute(sql, params)
            if cur.description is None:
                return [], []
            return [d.name for d in cur.description], [tuple(r) for r in cur.fetchall()]
        cur = self.con.execute(sql, params)
        if cur.description is None:
            return [], []
        return [d[0] for d in cur.description], [tuple(r) for r in cur.fetchall()]

    def scalar(self, sql: str, params: tuple = ()):
        _, rows = self.query(sql, params)
        return rows[0][0] if rows else None

    # -- catalog
    def tables(self) -> list[str]:
        if self.dialect == "sqlite":
            _, rows = self.query("SELECT name FROM sqlite_master WHERE type IN ('table','view') "
                                 "AND name NOT LIKE 'sqlite_%' ORDER BY name")
        elif self.dialect == "duckdb":
            _, rows = self.query("SELECT table_name FROM information_schema.tables "
                                 "WHERE table_schema = current_schema() ORDER BY 1")
        else:
            _, rows = self.query("SELECT table_name FROM information_schema.tables WHERE table_schema "
                                 "NOT IN ('pg_catalog','information_schema') ORDER BY 1")
        return [r[0] for r in rows]

    def columns(self, table: str) -> list[dict]:
        """[{name, type, notnull, pk}] or [] when the table is unknown."""
        key = table.lower()
        if key in self._cols:
            return self._cols[key]
        cols: list[dict] = []
        try:
            if self.dialect == "sqlite":
                _, rows = self.query(f"PRAGMA table_info({qi(table)})")
                pks = [r for r in rows if r[5]]
                cols = [{"name": r[1], "type": (r[2] or "").upper(), "notnull": bool(r[3]) or (
                    len(pks) == 1 and r[5] == 1 and "INT" in (r[2] or "").upper()),
                    "pk": len(pks) == 1 and bool(r[5])} for r in rows]
            else:
                _, rows = self.query(
                    "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                    "WHERE lower(table_name) = lower(?) ORDER BY ordinal_position", (table,))
                pk = self._pg_duck_pk(table)
                cols = [{"name": r[0], "type": str(r[1]).upper(), "notnull": r[2] == "NO",
                         "pk": [r[0]] == pk} for r in rows]
        except Exception:
            cols = []
        self._cols[key] = cols
        return cols

    def _pg_duck_pk(self, table: str) -> list[str]:
        try:
            if self.dialect == "duckdb":
                _, rows = self.query("SELECT constraint_column_names FROM duckdb_constraints() "
                                     "WHERE lower(table_name)=lower(?) AND constraint_type='PRIMARY KEY'",
                                     (table,))
                return list(rows[0][0]) if rows else []
            _, rows = self.query(
                "SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid "
                "AND a.attnum = ANY(i.indkey) WHERE i.indrelid = to_regclass(?) AND i.indisprimary",
                (table,))
            return [r[0] for r in rows]
        except Exception:
            return []

    def column(self, table: str, col: str) -> dict | None:
        for c in self.columns(table):
            if c["name"].lower() == col.lower():
                return c
        return None

    def is_unique(self, table: str, cols: list[str]) -> bool:
        """True when the combination of `cols` identifies at most one row of `table`."""
        key = (table.lower(), tuple(sorted(c.lower() for c in cols)))
        if key in self._unique:
            return self._unique[key]
        if len(cols) == 1:
            info = self.column(table, cols[0])
            if info and info["pk"]:
                self._unique[key] = True
                return True
        collist = ", ".join(qi(c) for c in cols)
        notnull = " AND ".join(f"{qi(c)} IS NOT NULL" for c in cols)
        dup = self.probe(f"SELECT 1 FROM {qi(table)} WHERE {notnull} "
                         f"GROUP BY {collist} HAVING COUNT(*) > 1 LIMIT 1")[1]
        self._unique[key] = not dup
        return not dup


# --------------------------------------------------------------------------- findings


@dataclass
class Finding:
    severity: str
    code: str
    message: str
    fix: str = ""
    snippet: str = ""
    extra: dict = field(default_factory=dict)

    def render(self) -> str:
        out = f"[{self.severity}] {self.code}: {self.message}"
        if self.snippet:
            out += f"\n    at: {self.snippet}"
        if self.fix:
            out += f"\n    fix: {self.fix}"
        return out


def short(node: exp.Expression, dialect: str, n: int = 90) -> str:
    s = node.sql(dialect=dialect)
    return s if len(s) <= n else s[: n - 3] + "..."


# --------------------------------------------------------------------------- analysis


class Analyzer:
    def __init__(self, db: DB | None, dialect: str):
        self.db = db
        self.dialect = dialect
        self.findings: list[Finding] = []
        self._seen: set[tuple] = set()
        self._cache: dict = {}

    def add(self, f: Finding) -> None:
        key = (f.code, f.snippet, f.message)
        if key not in self._seen:
            self._seen.add(key)
            self.findings.append(f)

    # -- resolution helpers
    @staticmethod
    def base_table(source) -> exp.Table | None:
        return source if isinstance(source, exp.Table) else None

    def table_name(self, t: exp.Table) -> str:
        return f"{t.db}.{t.name}" if t.db and self.dialect == "postgres" else t.name

    def resolve(self, col: exp.Column, scope: Scope) -> tuple[str, exp.Table | None] | None:
        """Return (alias, base Table or None) for a column inside a scope."""
        if col.table:
            src = scope.sources.get(col.table)
            return (col.table, self.base_table(src)) if src is not None else None
        hits = []
        for alias, src in scope.sources.items():
            t = self.base_table(src)
            if t is not None and self.db and self.db.column(self.table_name(t), col.name):
                hits.append((alias, t))
            elif isinstance(src, Scope) and col.name in getattr(src.expression, "named_selects", []):
                hits.append((alias, None))
        if len(hits) == 1:
            return hits[0]
        if len(scope.sources) == 1:
            alias, src = next(iter(scope.sources.items()))
            return alias, self.base_table(src)
        return None

    def col_info(self, col: exp.Column, scope: Scope) -> tuple[str, dict] | None:
        r = self.resolve(col, scope)
        if not r or r[1] is None or not self.db:
            return None
        table = self.table_name(r[1])
        info = self.db.column(table, col.name)
        return (table, info) if info else None

    def own(self, node: exp.Expression, scope: Scope) -> bool:
        return node.find_ancestor(exp.Select) is scope.expression or node is scope.expression

    def nodes(self, scope: Scope, kind):
        for n in scope.expression.find_all(kind):
            if self.own(n, scope):
                yield n

    def unique_derived(self, scope_src: Scope, cols: list[str]) -> bool | None:
        sel = scope_src.expression
        if not isinstance(sel, exp.Select):
            return None
        if sel.args.get("distinct") and set(c.lower() for c in sel.named_selects) <= set(c.lower() for c in cols):
            return True
        group = sel.args.get("group")
        if group:
            names = set()
            for g in group.expressions:
                names.add(g.alias_or_name.lower())
                for proj in sel.expressions:
                    if proj.unalias() == g or proj.unalias().sql() == g.sql():
                        names.add(proj.alias_or_name.lower())
            return names <= set(c.lower() for c in cols)
        if not group and any(isinstance(p.unalias(), exp.AggFunc) for p in sel.expressions):
            return True  # single-row aggregate
        return None

    def side_unique(self, scope: Scope, alias: str, cols: list[str]) -> bool | None:
        src = scope.sources.get(alias)
        if src is None:
            return None
        t = self.base_table(src)
        if t is not None:
            if not self.db:
                return None
            try:
                return self.db.is_unique(self.table_name(t), cols)
            except Exception:
                return None
        if isinstance(src, Scope):
            return self.unique_derived(src, cols)
        return None

    # -- checks
    def run(self, sql: str) -> list[Finding]:
        try:
            tree = sqlglot.parse_one(sql, read=self.dialect)
        except sqlglot.errors.ParseError as e:
            self.add(Finding(HIGH, "PARSE_ERROR", str(e).splitlines()[0]))
            return self.findings
        for scope in traverse_scope(tree):
            if not isinstance(scope.expression, exp.Select):
                continue
            self.check_joins(scope)
            self.check_not_in(scope)
            self.check_null_eq(scope)
            self.check_int_division(scope)
            self.check_values(scope)
            self.check_dates(scope)
            self.check_limit(scope)
        order = {HIGH: 0, WARN: 1, INFO: 2}
        self.findings.sort(key=lambda f: order[f.severity])
        return self.findings

    def join_pairs(self, scope: Scope, cond: exp.Expression | None, right: str, earlier: list[str]):
        """Equality pairs (left_alias, left_col, right_col) linking `right` to earlier aliases."""
        pairs = []
        if cond is None:
            return pairs
        for eq in cond.find_all(exp.EQ):
            a, b = eq.this, eq.expression
            if not (isinstance(a, exp.Column) and isinstance(b, exp.Column)):
                continue
            ra, rb = self.resolve(a, scope), self.resolve(b, scope)
            if not ra or not rb:
                continue
            if rb[0] == right and ra[0] in earlier:
                a, b, ra, rb = b, a, rb, ra
            if ra[0] == right and rb[0] in earlier:
                pairs.append((rb[0], b.name, a.name))
        return pairs

    def check_joins(self, scope: Scope) -> None:
        sel: exp.Select = scope.expression
        frm = sel.args.get("from_") or sel.args.get("from")
        joins = sel.args.get("joins") or []
        if not frm or not joins:
            return
        order = [frm.this.alias_or_name]
        multiplied: dict[str, str] = {}
        kind: dict[str, str] = {}  # "expand": a one-to-many join repeated it; "lookup": reached from many rows
        where = sel.args.get("where")
        for j in joins:
            right = j.this.alias_or_name
            cond = j.args.get("on")
            using = j.args.get("using")
            if using:
                names = [u.name for u in using]
                pairs = [(order[-1], n, n) for n in names]
            else:
                pairs = self.join_pairs(scope, cond, right, order)
                if not pairs and where is not None:
                    pairs = self.join_pairs(scope, where.this, right, order)
            if not pairs:
                if j.args.get("kind") == "CROSS" or cond is None:
                    self.add(Finding(
                        HIGH, "CARTESIAN_JOIN",
                        f"`{right}` is joined with no condition linking it to {', '.join(order)}: "
                        "every row is paired with every other row.",
                        "Add the join condition (ON ...). Use an explicit CROSS JOIN only if a cartesian "
                        "product is really intended.", short(j, self.dialect)))
                order.append(right)
                continue
            if j.side == "LEFT":
                self.check_left_join_filter(scope, right, where)
                if self.is_anti_join(scope, right, where):
                    order.append(right)  # only unmatched rows survive: nothing is duplicated
                    continue
            before, kind_before = dict(multiplied), dict(kind)
            # does the right side multiply earlier rows?
            right_cols = [p[2] for p in pairs]
            ru = self.side_unique(scope, right, right_cols)
            if ru is False:
                for a in order:
                    multiplied.setdefault(a, f"each row matches several `{right}` rows "
                                             f"({right}.{', '.join(right_cols)} is not unique)")
                    kind.setdefault(a, "expand")
            # does the left side multiply the right rows?
            by_left: dict[str, list[str]] = {}
            for la, lc, _ in pairs:
                by_left.setdefault(la, []).append(lc)
            for la, lcs in by_left.items():
                if la in before or self.side_unique(scope, la, lcs) is False:
                    why = (f"`{la}` rows are already duplicated" if la in before else
                           f"several `{la}` rows share the same {la}.{', '.join(lcs)}")
                    multiplied.setdefault(right, why)
                    kind.setdefault(right, kind_before.get(la, "expand") if la in before else "lookup")
            order.append(right)
        if multiplied:
            self.check_fanout(scope, multiplied, kind)

    ROWID = {"sqlite": "rowid", "duckdb": "rowid", "postgres": "ctid"}

    def confirm_dup(self, scope: Scope, alias: str) -> tuple[int, int] | None:
        """Run the query's FROM/JOIN/WHERE and count joined rows vs distinct `alias` rows.
        Returns (joined_rows, distinct_rows) or None when it cannot be measured."""
        if not self.db or self.base_table(scope.sources.get(alias)) is None:
            return None
        key = ("dup", id(scope.expression), alias)
        if key in self._cache:
            return self._cache[key]
        res = None
        try:
            probe = scope.expression.copy()
            group = probe.args.get("group")
            keys = [g.copy() for g in group.expressions] if group else []
            for arg in ("group", "order", "limit", "offset", "having", "distinct", "qualify"):
                probe.set(arg, None)
            rid = exp.column(self.ROWID[self.dialect], table=alias)
            # duplicates only matter inside a group: count distinct (group keys, row id)
            probe.set("expressions", [k.as_(f"__k{i}") for i, k in enumerate(keys)] + [rid.as_("__rid")])
            inner = probe.sql(dialect=self.dialect)
            n = self.db.probe(f"SELECT COUNT(*) FROM ({inner}) s")[1][0][0]
            probe.set("distinct", exp.Distinct())
            d = self.db.probe(f"SELECT COUNT(*) FROM ({probe.sql(dialect=self.dialect)}) s")[1][0][0]
            res = (int(n or 0), int(d or 0))
        except Exception:
            res = None
        self._cache[key] = res
        return res

    @staticmethod
    def value_columns(agg: exp.Expression):
        """Columns whose *values* are aggregated (not those only used in CASE/IF conditions)."""
        for c in agg.find_all(exp.Column):
            node, in_cond = c.parent, False
            while node is not None and node is not agg:
                if isinstance(node, (exp.Predicate, exp.Not, exp.And, exp.Or)):
                    in_cond = True
                    break
                node = node.parent
            if not in_cond:
                yield c

    def fanout_finding(self, scope, alias, why, severity, code, msg, fix, snippet):
        conf = self.confirm_dup(scope, alias)
        if conf is not None:
            n, d = conf
            if n <= d:
                self.add(Finding(INFO, code, f"{msg} The join could duplicate `{alias}` rows ({why}), "
                                 "but with these filters it does not on the current data.", "", snippet))
                return
            self.add(Finding(severity, code, f"{msg} Confirmed on the data: {n} joined rows for {d} "
                             f"distinct `{alias}` rows ({why}).", fix, snippet, {"joined": n, "distinct": d}))
            return
        self.add(Finding(WARN if severity == HIGH else severity, code,
                         f"{msg} The join can duplicate `{alias}` rows ({why}).", fix, snippet))

    def check_fanout(self, scope: Scope, multiplied: dict[str, str], kind: dict[str, str]) -> None:
        sel = scope.expression
        has_agg = False
        for agg in self.nodes(scope, exp.AggFunc):
            if not isinstance(agg, (exp.Sum, exp.Avg, exp.Count)):
                continue
            has_agg = True
            if isinstance(agg.this, exp.Distinct):
                continue
            if isinstance(agg, exp.Count) and (isinstance(agg.this, exp.Star) or agg.this is None):
                main = next(iter(scope.sources))
                if main in multiplied:
                    self.fanout_finding(
                        scope, main, multiplied[main], WARN, "FANOUT_COUNT",
                        f"COUNT(*) counts joined rows, not `{main}` rows.",
                        f"Use COUNT(DISTINCT {main}.<key>) if you mean to count `{main}`, or filter "
                        "with EXISTS (...) instead of joining.", short(agg, self.dialect))
                continue
            aliases = []
            for c in self.value_columns(agg):
                r = self.resolve(c, scope)
                if r and r[0] not in aliases:
                    aliases.append(r[0])
            hit = [a for a in aliases if a in multiplied]
            if hit:
                a = hit[0]
                name = type(agg).__name__.upper()
                lookup = kind.get(a) == "lookup" and not isinstance(agg, exp.Count)
                self.fanout_finding(
                    scope, a, multiplied[a], WARN if lookup else HIGH, "FANOUT_AGGREGATE",
                    (f"{name} over `{a}` values repeats each `{a}` row once per matching row: right if "
                     f"you mean one value per joined row (e.g. a price per order line), wrong if you mean "
                     f"one value per `{a}` row.") if lookup else
                    (f"{name} over `{a}` values is inflated by the join: the same `{a}` row is counted "
                     "several times."),
                    f"Aggregate `{a}` before joining (subquery/CTE grouped by its key), use "
                    "COUNT(DISTINCT ...), or replace the join with WHERE EXISTS (...).",
                    short(agg, self.dialect))
        if not has_agg and not sel.args.get("distinct") and not sel.args.get("group"):
            projected = set()
            for c in self.nodes(scope, exp.Column):
                if c.find_ancestor(exp.Where, exp.Join, exp.Order) is None:
                    r = self.resolve(c, scope)
                    if r:
                        projected.add(r[0])
            if projected and projected <= set(multiplied):
                a = sorted(projected)[0]
                self.fanout_finding(
                    scope, a, multiplied[a], WARN, "DUPLICATE_ROWS",
                    f"The result lists the same `{a}` row several times.",
                    "Use SELECT DISTINCT or filter with WHERE EXISTS (...) instead of joining.", "")

    def is_anti_join(self, scope: Scope, right: str, where: exp.Where | None) -> bool:
        """LEFT JOIN r ... WHERE r.col IS NULL (with no other filter on r)."""
        if where is None:
            return False
        for isn in where.find_all(exp.Is):
            if isinstance(isn.expression, exp.Null) and isinstance(isn.this, exp.Column) \
                    and not isinstance(isn.parent, exp.Not) and isn.find_ancestor(exp.Or) is None:
                r = self.resolve(isn.this, scope)
                if r and r[0] == right:
                    return True
        return False

    def check_left_join_filter(self, scope: Scope, right: str, where: exp.Where | None) -> None:
        if where is None:
            return
        for c in where.find_all(exp.Column):
            r = self.resolve(c, scope)
            if not r or r[0] != right:
                continue
            pred = c.parent
            while pred is not None and not isinstance(pred, (exp.Predicate, exp.Not)) and pred is not where:
                pred = pred.parent
            if isinstance(pred, exp.Is) and isinstance(pred.expression, exp.Null) \
                    and not isinstance(pred.parent, exp.Not):
                continue  # anti-join pattern: LEFT JOIN ... WHERE r.id IS NULL
            if pred is not None and pred.find_ancestor(exp.Or) is not None:
                continue
            self.add(Finding(
                WARN, "LEFT_JOIN_FILTERED",
                f"WHERE filters on `{right}`, the right side of a LEFT JOIN: rows with no match are "
                "dropped, so this behaves like an INNER JOIN.",
                f"Move the condition into the ON clause of the LEFT JOIN on `{right}` to keep "
                "unmatched rows.", short(pred if pred is not None else c, self.dialect)))
            return

    def check_not_in(self, scope: Scope) -> None:
        for n in self.nodes(scope, exp.Not):
            inn = n.this
            if not isinstance(inn, exp.In) or not inn.args.get("query"):
                continue
            sub = inn.args["query"]
            sub_sel = sub.this if isinstance(sub, exp.Subquery) else sub
            if not isinstance(sub_sel, exp.Select) or len(sub_sel.expressions) != 1:
                continue
            nulls = None
            if self.db:
                try:
                    proj = sub_sel.expressions[0].alias_or_name or "c"
                    probe = sub_sel.copy()
                    probe.set("expressions", [sub_sel.expressions[0].unalias().as_("__v")])
                    nulls = self.db.probe(f"SELECT COUNT(*) FROM ({probe.sql(dialect=self.dialect)}) s "
                                          "WHERE s.__v IS NULL")[1][0][0]
                except Exception:
                    nulls = None
            snippet = short(n, self.dialect)
            fix = ("Use NOT EXISTS (SELECT 1 FROM ... WHERE ... = outer.col), or add "
                   "`WHERE <col> IS NOT NULL` inside the subquery.")
            if nulls:
                self.add(Finding(
                    HIGH, "NOT_IN_NULL",
                    f"The NOT IN subquery returns {nulls} NULL value(s). `x NOT IN (..., NULL)` is never "
                    "true, so this condition filters out every row.", fix, snippet))
            elif nulls is None:
                self.add(Finding(
                    WARN, "NOT_IN_NULL",
                    "NOT IN (subquery) returns no rows at all as soon as the subquery yields a NULL.",
                    fix, snippet))

    def check_null_eq(self, scope: Scope) -> None:
        for n in self.nodes(scope, exp.Binary):
            if isinstance(n, (exp.EQ, exp.NEQ)) and (isinstance(n.this, exp.Null) or
                                                      isinstance(n.expression, exp.Null)):
                op = "IS NULL" if isinstance(n, exp.EQ) else "IS NOT NULL"
                self.add(Finding(
                    HIGH, "EQUALS_NULL",
                    "Comparing with NULL using = or <> is never true: this condition matches no row.",
                    f"Use `{op}`.", short(n, self.dialect)))

    def is_int(self, node: exp.Expression, scope: Scope) -> bool:
        node = node.unnest() if isinstance(node, exp.Paren) else node
        if isinstance(node, exp.Paren):
            return self.is_int(node.this, scope)
        if isinstance(node, exp.Literal):
            return not node.is_string and node.is_int
        if isinstance(node, exp.Count):
            return True
        if isinstance(node, exp.Cast):
            return any(t in node.to.sql().upper() for t in INT_TYPES)
        if isinstance(node, (exp.Sum, exp.Min, exp.Max, exp.Abs)):
            return self.is_int(node.this, scope)
        if isinstance(node, (exp.Add, exp.Sub, exp.Mul, exp.Mod)):
            return self.is_int(node.this, scope) and self.is_int(node.expression, scope)
        if isinstance(node, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Is, exp.In, exp.Like)):
            return self.dialect == "sqlite"  # booleans are integers in SQLite
        if isinstance(node, exp.Case):
            branches = [i.args.get("true") for i in node.args.get("ifs", [])]
            if node.args.get("default") is not None:
                branches.append(node.args["default"])
            return bool(branches) and all(b is not None and self.is_int(b, scope) for b in branches)
        if isinstance(node, exp.Column):
            ci = self.col_info(node, scope)
            if not (ci and any(t in ci[1]["type"] for t in INT_TYPES)):
                return False
            if self.dialect == "sqlite":  # declared INTEGER does not mean the values are integers
                try:
                    _, rows = self.db.probe(f"SELECT 1 FROM {qi(ci[0])} WHERE typeof({qi(ci[1]['name'])}) "
                                            "NOT IN ('integer', 'null') LIMIT 1")
                    return not rows
                except Exception:
                    return True
            return True
        return False

    def check_int_division(self, scope: Scope) -> None:
        if self.dialect == "duckdb":
            return  # `/` is float division in DuckDB
        for d in self.nodes(scope, exp.Div):
            if self.is_int(d.this, scope) and self.is_int(d.expression, scope):
                self.add(Finding(
                    HIGH, "INTEGER_DIVISION",
                    "Both sides of this division are integers, so the result is truncated "
                    "(e.g. 37 / 400 = 0).",
                    "Multiply by 1.0 first: `1.0 * a / b`, or CAST(a AS REAL/NUMERIC).",
                    short(d, self.dialect)))

    def literal_pairs(self, scope: Scope):
        for n in self.nodes(scope, exp.Predicate):
            if isinstance(n, exp.EQ):
                a, b = n.this, n.expression
                if isinstance(b, exp.Column) and isinstance(a, exp.Literal):
                    a, b = b, a
                if isinstance(a, exp.Column) and isinstance(b, exp.Literal) and b.is_string:
                    yield n, a, [b.this]
            elif isinstance(n, exp.In) and isinstance(n.this, exp.Column) and n.expressions:
                lits = [e.this for e in n.expressions if isinstance(e, exp.Literal) and e.is_string]
                if lits:
                    yield n, n.this, lits

    def check_values(self, scope: Scope) -> None:
        if not self.db:
            return
        for node, col, lits in self.literal_pairs(scope):
            ci = self.col_info(col, scope)
            if not ci:
                continue
            table, info = ci
            if DATE_ONLY.match(lits[0]) or HAS_TIME.match(lits[0]):
                continue
            c, t = qi(info["name"]), qi(table)
            try:
                if not self.db.probe(f"SELECT 1 FROM {t} LIMIT 1")[1]:
                    continue  # empty table: nothing to compare with
            except Exception:
                continue
            for lit in lits:
                try:
                    n = self.db.probe(f"SELECT 1 FROM {t} WHERE CAST({c} AS VARCHAR) = ? LIMIT 1", (lit,))[1]
                    if n:
                        continue
                    _, rows = self.db.probe(
                        f"SELECT DISTINCT CAST({c} AS VARCHAR) FROM {t} "
                        f"WHERE LOWER(TRIM(CAST({c} AS VARCHAR))) = LOWER(TRIM(?)) LIMIT 5", (lit,))
                    near = [r[0] for r in rows]
                    if not near:
                        _, rows = self.db.probe(
                            f"SELECT DISTINCT CAST({c} AS VARCHAR) FROM {t} WHERE {c} IS NOT NULL LIMIT 2000")
                        near = difflib.get_close_matches(lit, [r[0] for r in rows], n=3, cutoff=0.6)
                except Exception:
                    continue
                hint = f" Did you mean {', '.join(repr(v) for v in near)}?" if near else ""
                self.add(Finding(
                    HIGH, "VALUE_NOT_FOUND",
                    f"No row of {table}.{info['name']} equals {lit!r}, so this filter matches nothing.{hint}",
                    f"List the real values with: sqlsanity.py values TARGET {table}.{info['name']}",
                    short(node, self.dialect), {"suggestions": near}))

    def has_time(self, table: str, info: dict) -> bool:
        if any(t in info["type"] for t in ("TIMESTAMP", "DATETIME")):
            return True
        if info["type"] and not any(t in info["type"] for t in TEXT_TYPES):
            return False
        try:
            _, rows = self.db.probe(f"SELECT {qi(info['name'])} FROM {qi(table)} "
                                    f"WHERE {qi(info['name'])} IS NOT NULL LIMIT 50")
        except Exception:
            return False
        return any(HAS_TIME.match(str(r[0])) for r in rows)

    def check_dates(self, scope: Scope) -> None:
        if not self.db:
            return
        for n in self.nodes(scope, exp.Predicate):
            col, lit, kind = None, None, None
            if isinstance(n, exp.Between) and isinstance(n.this, exp.Column):
                col, lit, kind = n.this, n.args.get("high"), "upper"
            elif isinstance(n, (exp.LTE, exp.EQ, exp.GT)):
                a, b = n.this, n.expression
                if isinstance(a, exp.Column) and isinstance(b, exp.Literal):
                    col, lit = a, b
                    kind = {exp.LTE: "upper", exp.EQ: "eq", exp.GT: "gt"}[type(n)]
            if col is None or not isinstance(lit, exp.Literal) or not DATE_ONLY.match(lit.this):
                continue
            ci = self.col_info(col, scope)
            if not ci or not self.has_time(*ci):
                continue
            d = lit.this
            if kind == "upper":
                self.add(Finding(
                    HIGH, "DATE_UPPER_BOUND",
                    f"`{col.sql()}` holds date *and time*, so `<= '{d}'` stops at {d} 00:00:00 and drops "
                    f"everything that happened later on {d}.",
                    f"Use a half-open range: `{col.sql()} >= <start> AND {col.sql()} < <day after {d}>`.",
                    short(n, self.dialect)))
            elif kind == "eq":
                self.add(Finding(
                    HIGH, "DATE_EQUALS",
                    f"`{col.sql()}` holds date and time, so `= '{d}'` only matches events at exactly "
                    "midnight.", f"Use `{col.sql()} >= '{d}' AND {col.sql()} < <next day>`.",
                    short(n, self.dialect)))
            elif kind == "gt":
                self.add(Finding(
                    WARN, "DATE_LOWER_BOUND",
                    f"`{col.sql()}` holds date and time, so `> '{d}'` still includes events on {d} after "
                    "midnight.", f"Use `>= <day after {d}>` to exclude that day.", short(n, self.dialect)))

    def check_limit(self, scope: Scope) -> None:
        sel = scope.expression
        if sel.args.get("limit") and not sel.args.get("order"):
            lim = sel.args["limit"].expression
            if isinstance(lim, exp.Literal) and lim.this == "1" and not sel.args.get("joins") \
                    and not sel.args.get("group"):
                return
            self.add(Finding(
                WARN, "LIMIT_WITHOUT_ORDER",
                "LIMIT without ORDER BY returns arbitrary rows: a 'top N' answer can change between runs.",
                "Add ORDER BY (with a tie-breaker column).", short(sel.args["limit"], self.dialect)))


def check_sql(db: DB | None, sql: str, dialect: str | None = None) -> list[Finding]:
    return Analyzer(db, dialect or (db.dialect if db else "sqlite")).run(sql)


# --------------------------------------------------------------------------- formatting


def fmt_table(cols: list[str], rows: list[tuple], max_rows: int = 50) -> str:
    shown = rows[:max_rows]
    cells = [[("NULL" if v is None else str(v)) for v in r] for r in shown]
    widths = [min(40, max([len(c)] + [len(r[i]) for r in cells])) for i, c in enumerate(cols)]
    line = lambda vals: "| " + " | ".join(v[:40].ljust(w) for v, w in zip(vals, widths)) + " |"
    out = [line(cols), "|" + "|".join("-" * (w + 2) for w in widths) + "|"] + [line(r) for r in cells]
    if len(rows) > max_rows:
        out.append(f"... {len(rows) - max_rows} more rows ({len(rows)} total)")
    else:
        out.append(f"({len(rows)} row{'s' if len(rows) != 1 else ''})")
    return "\n".join(out)


def cmd_schema(db: DB, tables: list[str] | None) -> str:
    out = [f"# {db.target} ({db.dialect})"]
    for t in tables or db.tables():
        cols = db.columns(t)
        try:
            n = db.scalar(f"SELECT COUNT(*) FROM {qi(t)}")
        except Exception as e:
            out.append(f"\n## {t}: unreadable ({e})")
            continue
        out.append(f"\n## {t}  ({n} rows)")
        for c in cols:
            name, qc = c["name"], qi(c["name"])
            try:
                nulls, distinct = db.query(
                    f"SELECT SUM(CASE WHEN {qc} IS NULL THEN 1 ELSE 0 END), COUNT(DISTINCT {qc}) "
                    f"FROM {qi(t)}")[1][0]
                _, sample = db.query(f"SELECT DISTINCT CAST({qc} AS VARCHAR) FROM {qi(t)} "
                                     f"WHERE {qc} IS NOT NULL LIMIT 4")
            except Exception:
                nulls, distinct, sample = None, None, []
            tags = []
            if c["pk"]:
                tags.append("PK")
            if n and distinct == n and not c["pk"]:
                tags.append("unique")
            if nulls:
                tags.append(f"{nulls} NULL")
            samples = ", ".join(repr(s[0][:30]) for s in sample)
            out.append(f"- {name} {c['type'] or '?'}"
                       + (f" [{' '.join(tags)}]" if tags else "")
                       + (f" — {distinct} distinct" if distinct is not None else "")
                       + (f", e.g. {samples}" if samples else ""))
    return "\n".join(out)


def cmd_values(db: DB, ref: str, like: str | None, top: int) -> str:
    if "." not in ref:
        sys.exit("values: use table.column")
    table, col = ref.rsplit(".", 1)
    qc, qt = qi(col), qi(table)
    where, params = "", ()
    if like:
        where, params = f"WHERE LOWER(CAST({qc} AS VARCHAR)) LIKE ?", (f"%{like.lower()}%",)
    cols, rows = db.query(f"SELECT {qc} AS value, COUNT(*) AS n FROM {qt} {where} "
                          f"GROUP BY {qc} ORDER BY COUNT(*) DESC LIMIT {int(top)}", params)
    return fmt_table(cols, rows, top)


def read_sql(args) -> str:
    if args.file:
        return Path(args.file).read_text()
    if args.sql == "-" or args.sql is None:
        return sys.stdin.read()
    return args.sql


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="sqlsanity", description=__doc__.split("\n\n")[0])
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("schema", help="compact schema + data profile")
    s.add_argument("target")
    s.add_argument("--tables", help="comma-separated subset")
    v = sub.add_parser("values", help="most frequent values of a column")
    v.add_argument("target")
    v.add_argument("ref", help="table.column")
    v.add_argument("--like")
    v.add_argument("--top", type=int, default=20)
    for name in ("check", "run"):
        c = sub.add_parser(name, help="lint a query against the data" if name == "check"
                           else "check, then execute and print the result")
        c.add_argument("target")
        c.add_argument("sql", nargs="?")
        c.add_argument("-f", "--file")
        c.add_argument("--json", action="store_true")
        if name == "run":
            c.add_argument("--max-rows", type=int, default=50)
    args = p.parse_args(argv)

    db = DB(args.target)
    if args.cmd == "schema":
        print(cmd_schema(db, args.tables.split(",") if args.tables else None))
        return 0
    if args.cmd == "values":
        print(cmd_values(db, args.ref, args.like, args.top))
        return 0

    sql = read_sql(args)
    findings = check_sql(db, sql)
    high = any(f.severity == HIGH for f in findings)
    result = None
    if args.cmd == "run" and not any(f.code == "PARSE_ERROR" for f in findings):
        try:
            result = db.query(sql)
        except Exception as e:
            print(f"SQL error: {e}", file=sys.stderr)
            return 2
    if getattr(args, "json", False):
        payload = {"findings": [asdict(f) for f in findings]}
        if result:
            payload["columns"], payload["rows"] = result[0], [list(r) for r in result[1][:args.max_rows]]
        print(json.dumps(payload, default=str, ensure_ascii=False))
        return 1 if high else 0
    if findings:
        print("\n".join(f.render() for f in findings))
    else:
        print("OK: no silent-wrong-answer pattern found.")
    if result is not None:
        print()
        print(fmt_table(result[0], result[1], args.max_rows))
        if not result[1]:
            print("note: 0 rows. Check filter values with `values` before concluding 'none'.")
    return 1 if high else 0


if __name__ == "__main__":
    sys.exit(main())
