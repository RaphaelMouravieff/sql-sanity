<p align="center">
  <img src="assets/hero.png" alt="8 plausible SQL queries that run fine and return the wrong number, each flagged by sql-sanity" width="100%">
</p>

<h1 align="center">sql-sanity</h1>

<p align="center">
  <b>Catch SQL that runs fine and returns the wrong number.</b><br>
  A data-aware checker + an Agent Skill for Claude Code, Codex, Cursor and any agent that writes SQL.
</p>

<p align="center">
  <a href="https://github.com/RaphaelMouravieff/sql-sanity/actions"><img src="https://github.com/RaphaelMouravieff/sql-sanity/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/SQLite%20%7C%20Postgres%20%7C%20DuckDB%20%7C%20CSV-supported-7ee0a1" alt="Databases">
  <img src="https://img.shields.io/badge/read--only-always-blue" alt="Read-only">
  <img src="https://img.shields.io/badge/license-MIT-lightgrey" alt="MIT">
</p>

---

A SQL error is easy: you see it. The dangerous bugs are the queries that **succeed**: a join
that repeats rows and inflates a revenue by 60%, a `NOT IN` that silently returns nothing
because of one NULL, `WHERE country = 'france'` when the data says `'France'`,
`37 / 400 = 0`. Nothing crashes, and someone puts the number in a slide.

`sqlsanity` reads the query **and looks at the data** (key uniqueness, NULLs, real values,
date formats) to flag these bugs before the number leaves the terminal.

<p align="center"><img src="assets/demo.png" alt="sqlsanity flags a join fan-out that inflates a SUM" width="90%"></p>

## Found in the wild: 59 wrong gold answers in BIRD

<p align="center"><img src="assets/bird.png" alt="59 wrong gold answers found in BIRD" width="90%"></p>

[BIRD](https://bird-bench.github.io) is one of the reference benchmarks for text-to-SQL. We ran
`sqlsanity` on the 1,534 gold queries of its dev set: **no LLM, no API key, 75 seconds on a
laptop**. It raised 78 high-severity findings. We reviewed each one by hand:

| Verdict | Queries |
|---|---|
| The gold query answers a different question than the one asked | **59** |
| Technically right, but harmless here or the question is ambiguous | 12 |
| False positive | 7 |

Most of the 59 count joined rows instead of entities. Two examples:

- *"How many male patients have their GOT in the normal range?"* The gold query joins
  patients to their lab tests and returns **1,924**: the number of tests. There are **45** patients.
- *"How many French drivers obtain a lap time under 2 minutes?"* Gold: **24,465** (lap records).
  Drivers: **9**.

It also caught a gold filter on `element = 'c1'` (digit one) where chlorine is stored as
`'cl'`, and one on `'Mornington'` where the data says `'mornington'`.

Every finding and our verdict are in [`bird/high_findings_reviewed.csv`](bird/high_findings_reviewed.csv);
reproduce with [`bird/scan_bird.py`](bird/scan_bird.py). Annotation errors in BIRD are
documented in depth by [a 2026 study](https://arxiv.org/abs/2601.08778), which found far
more with an LLM agent plus human review. The point here is different: a cheap, deterministic
check catches a whole class of them, and the same check runs on *your* queries.

## Quickstart

**As a skill for your coding agent** (the agent follows the procedure and runs the checker by itself):

```bash
# Claude Code
/plugin marketplace add RaphaelMouravieff/sql-sanity
/plugin install sql-sanity@sql-sanity

# Codex, Cursor, Gemini CLI, Claude Code... (via the open skills CLI)
npx skills add RaphaelMouravieff/sql-sanity
```

Then just ask your agent a question about your data. The skill triggers whenever it writes SQL.

**As a CLI:**

```bash
pip install "sql-sanity[duckdb] @ git+https://github.com/RaphaelMouravieff/sql-sanity"

sqlsanity schema  shop.db                        # compact schema + data profile
sqlsanity values  shop.db customers.country      # real values, before you filter on one
sqlsanity check   shop.db "SELECT ..."           # findings only (exit 1 on HIGH)
sqlsanity run     shop.db -f query.sql           # findings, then the result
```

Targets: a SQLite file, a `.duckdb` file, a CSV / Parquet / JSON file **or a folder of them**,
or a `postgresql://` URL. Connections are always opened read-only.

## What it catches

| Code | Severity | The bug | Example |
|---|---|---|---|
| `FANOUT_AGGREGATE` | HIGH | SUM/AVG/COUNT over rows a one-to-many join duplicated | `SUM(o.total) FROM orders o JOIN shipments s` |
| `FANOUT_COUNT` | WARN | `COUNT(*)` counts joined rows, not entities | orders × order lines |
| `DUPLICATE_ROWS` | WARN | a list repeats the same entity | customers × orders |
| `NOT_IN_NULL` | HIGH | `NOT IN (subquery)` where the subquery yields a NULL: matches nothing | `id NOT IN (SELECT referred_by ...)` |
| `EQUALS_NULL` | HIGH | `= NULL` / `<> NULL` is never true | `WHERE country = NULL` |
| `VALUE_NOT_FOUND` | HIGH | a literal that matches no row, with suggestions | `'france'` → did you mean `'France'`? |
| `INTEGER_DIVISION` | HIGH | int / int truncates (SQLite, Postgres) | `SUM(refunded) / COUNT(*)` = 0 |
| `DATE_UPPER_BOUND` | HIGH | date-only upper bound on a datetime column drops the last day | `BETWEEN '2024-12-01' AND '2024-12-31'` |
| `DATE_EQUALS` | HIGH | `= '2024-12-31'` on a datetime only matches midnight | |
| `LEFT_JOIN_FILTERED` | WARN | WHERE on the right table turns a LEFT JOIN into an INNER JOIN | `LEFT JOIN orders o ... WHERE o.status = 'paid'` |
| `CARTESIAN_JOIN` | HIGH | a table joined with no condition | `FROM orders, customers` |
| `LIMIT_WITHOUT_ORDER` | WARN | "top N" with no ORDER BY is arbitrary | |

The fan-out check is not a pattern match: it asks the database whether each join key is
unique, follows duplication through chains of joins, and knows that a `GROUP BY`/`DISTINCT`
subquery or an anti-join (`LEFT JOIN ... WHERE x.id IS NULL`) does not duplicate anything.
Then it **confirms on the data**: it runs the query's own joins and filters and compares the
number of joined rows with the number of distinct rows. If nothing is actually duplicated, the
finding is downgraded to INFO.

## The skill: a procedure, not just a linter

[`SKILL.md`](plugins/sql-sanity/skills/sql-sanity/SKILL.md) tells the agent to:

1. **Ground the schema** and write down each table's grain (one row = one order? one parcel?).
2. **Ground every literal** against the real values before filtering on it.
3. **Decompose the question** into 2–4 sub-questions and execute each one (partial execution),
   watching intermediate counts: a count that grows after a join means duplicated rows.
4. **Run the final query through the checker**, fix every HIGH finding.
5. **Sanity-check the answer** against a simpler query or an order of magnitude.
6. **Report** the answer with the SQL, the assumptions and the checks.

Step 3 comes from research on table question answering, which decomposes a question into
relational sub-queries and executes them step by step
([ACL 2024](https://aclanthology.org/2024.acl-long.564/)).

## Try the traps yourself

`traps/` ships a small, deterministic shop database (`shop.db`: customers, orders, order lines,
split shipments, NULL countries, timestamps stored as text) and 8 questions, each with a
plausible query and a correct one ([`traps.json`](traps/traps.json)).

```bash
python traps/run_traps.py
# fanout_sum      plausible=229406.0  correct=143774.0  caught  FANOUT_AGGREGATE
# ...
# 8/8 traps caught, 0 false alarms on the correct queries
```

Point your own text-to-SQL system at `traps/shop.db` and see how it does.

### Honest note: do frontier agents fall for these?

On this small, clean demo schema, **not much**. We asked Claude Sonnet and Claude Haiku (as
agents with a SQLite shell, no skill) the 8 questions: both answered all 8 correctly. These
traps are textbook, and good models know the textbook.

Real schemas are another story, as the BIRD results above show: whether a join key is unique,
whether a column has NULLs or a time part, is information that lives in the data, not in the
question. That is what `sqlsanity` checks. It matters most for one-shot text-to-SQL pipelines,
small and local models, large messy schemas, and SQL written by people that nobody reviews.

If you run the traps against a model or a pipeline, open an issue with the result: we'll add
a results table.

## How it works

- Parses the query with [sqlglot](https://github.com/tobymao/sqlglot) (any dialect it reads),
  walks every scope (subqueries, CTEs), resolves aliases.
- Runs small read-only probes: `GROUP BY key HAVING COUNT(*) > 1` for uniqueness, joined vs
  distinct row counts, NULL counts in `NOT IN` subqueries, exact and case-insensitive value
  lookups, a sample of date values. Probes time out after a few seconds on large tables.
- A single Python file, one dependency, no LLM call, no network.

## Limits

It does not know your business rules (does "revenue" include refunds? which time zone?), and it
analyzes one query at a time. It can miss bugs and it will sometimes warn on a query that is
fine on purpose: findings come with a reason so you, or your agent, can decide.

## Development

```bash
pip install -e ".[dev]"
python traps/build_db.py      # rebuild traps/shop.db (deterministic)
pytest -q                     # SQLite + DuckDB; set SQLSANITY_PG_URL to also test Postgres
```

## Citation

If this is useful in your research on text-to-SQL or table QA:

```bibtex
@inproceedings{mouravieff2024learning,
  title     = {Learning Relational Decomposition of Queries for Question Answering from Tables},
  author    = {Mouravieff, Rapha{\"e}l and Piwowarski, Benjamin and Lamprier, Sylvain},
  booktitle = {Proceedings of the 62nd Annual Meeting of the Association for Computational Linguistics},
  year      = {2024}
}
```

## License

MIT
