import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "plugins/sql-sanity/skills/sql-sanity/scripts/sqlsanity.py"
sys.path.insert(0, str(SCRIPT.parent))
import sqlsanity  # noqa: E402

DB_PATH = ROOT / "traps" / "shop.db"
TRAPS = json.loads((ROOT / "traps" / "traps.json").read_text())


@pytest.fixture(scope="module")
def db():
    return sqlsanity.DB(str(DB_PATH))


def codes(db, sql, include_info=False):
    return [f.code for f in sqlsanity.check_sql(db, sql) if include_info or f.severity != "INFO"]


@pytest.mark.parametrize("trap", TRAPS, ids=[t["id"] for t in TRAPS])
def test_trap_is_caught(db, trap):
    found = codes(db, trap["naive_sql"])
    for code in trap["expected"]:
        assert code in found, found


@pytest.mark.parametrize("trap", TRAPS, ids=[t["id"] for t in TRAPS])
def test_correct_query_is_clean(db, trap):
    assert codes(db, trap["correct_sql"]) == []


@pytest.mark.parametrize("trap", TRAPS, ids=[t["id"] for t in TRAPS])
def test_trap_really_changes_the_answer(db, trap):
    _, a = db.query(trap["naive_sql"])
    _, b = db.query(trap["correct_sql"])
    assert a != b


CLEAN = [
    # many-to-one joins never duplicate the many side
    "SELECT c.country, SUM(i.quantity * i.unit_price_cents) FROM customers c "
    "JOIN orders o ON o.customer_id = c.id JOIN order_items i ON i.order_id = o.id GROUP BY c.country",
    "SELECT o.id, o.total_cents, c.name FROM orders o JOIN customers c ON c.id = o.customer_id",
    "SELECT SUM(i.quantity) FROM order_items i JOIN products p ON p.id = i.product_id WHERE p.category = 'Books'",
    # pre-aggregated CTE / subquery is unique on its group key
    "WITH per_order AS (SELECT order_id, COUNT(*) AS n FROM shipments GROUP BY order_id) "
    "SELECT SUM(o.total_cents) FROM orders o JOIN per_order p ON p.order_id = o.id",
    "SELECT SUM(o.total_cents) FROM orders o JOIN (SELECT DISTINCT order_id FROM shipments) s ON s.order_id = o.id",
    # distinct aggregates are immune to fan-out
    "SELECT COUNT(DISTINCT o.id) FROM orders o JOIN shipments s ON s.order_id = o.id",
    # ordered top-N
    "SELECT p.name, SUM(i.quantity) AS q FROM order_items i JOIN products p ON p.id = i.product_id "
    "GROUP BY p.name ORDER BY q DESC LIMIT 5",
    # float division, half-open date range, NOT IN on a NOT NULL column
    "SELECT AVG(total_cents) / 100.0 FROM orders",
    "SELECT COUNT(*) FROM orders WHERE ordered_at >= '2024-12-01' AND ordered_at < '2025-01-01'",
    "SELECT COUNT(*) FROM customers WHERE id NOT IN (SELECT customer_id FROM orders)",
    # anti-join
    "SELECT COUNT(*) FROM customers c LEFT JOIN orders o ON o.customer_id = c.id WHERE o.id IS NULL",
    # value that exists
    "SELECT COUNT(*) FROM orders WHERE status IN ('paid', 'refunded')",
    "SELECT * FROM customers LIMIT 1",
]


@pytest.mark.parametrize("sql", CLEAN)
def test_no_false_alarm(db, sql):
    assert codes(db, sql) == []


def test_cartesian(db):
    assert "CARTESIAN_JOIN" in codes(db, "SELECT COUNT(*) FROM orders, customers")
    assert codes(db, "SELECT COUNT(*) FROM orders o, customers c WHERE c.id = o.customer_id") == []


def test_limit_without_order(db):
    assert "LIMIT_WITHOUT_ORDER" in codes(db, "SELECT name FROM products LIMIT 3")


def test_value_suggestion(db):
    f = [f for f in sqlsanity.check_sql(db, "SELECT * FROM customers WHERE country = 'Frnace'")
         if f.code == "VALUE_NOT_FOUND"][0]
    assert f.extra["suggestions"] == ["France"]


def test_reversed_join_direction(db):
    # items -> orders: orders is duplicated once per item
    assert "FANOUT_AGGREGATE" in codes(
        db, "SELECT SUM(o.total_cents) FROM order_items i JOIN orders o ON o.id = i.order_id")


def test_parse_error(db):
    assert codes(db, "SELEC nope FROM") == ["PARSE_ERROR"]


def test_cli_exit_codes():
    py = sys.executable
    bad = subprocess.run([py, str(SCRIPT), "check", str(DB_PATH), "SELECT * FROM customers WHERE country = NULL"],
                         capture_output=True, text=True)
    assert bad.returncode == 1 and "EQUALS_NULL" in bad.stdout
    good = subprocess.run([py, str(SCRIPT), "run", str(DB_PATH), "SELECT COUNT(*) AS n FROM products"],
                          capture_output=True, text=True)
    assert good.returncode == 0 and "| 11" in good.stdout
    js = subprocess.run([py, str(SCRIPT), "check", "--json", str(DB_PATH), "SELECT 1 / 2"],
                        capture_output=True, text=True)
    assert json.loads(js.stdout)["findings"][0]["code"] == "INTEGER_DIVISION"


def test_schema_and_values():
    py = sys.executable
    out = subprocess.run([py, str(SCRIPT), "schema", str(DB_PATH)], capture_output=True, text=True).stdout
    assert "## shipments" in out and "33 NULL" in out
    out = subprocess.run([py, str(SCRIPT), "values", str(DB_PATH), "customers.country"],
                         capture_output=True, text=True).stdout
    assert "France" in out and "NULL" in out


def test_read_only():
    with pytest.raises(Exception):
        sqlsanity.DB(str(DB_PATH)).query("DELETE FROM products")


def test_duckdb_csv_folder(tmp_path):
    pytest.importorskip("duckdb")
    import sqlite3
    con = sqlite3.connect(DB_PATH)
    for table in ("orders", "shipments"):
        cur = con.execute(f"SELECT * FROM {table}")
        cols = [d[0] for d in cur.description]
        lines = [",".join(cols)] + [",".join("" if v is None else str(v) for v in r) for r in cur]
        (tmp_path / f"{table}.csv").write_text("\n".join(lines) + "\n")
    db = sqlsanity.DB(str(tmp_path))
    assert db.dialect == "duckdb"
    assert "FANOUT_AGGREGATE" in codes(db, "SELECT SUM(o.total_cents) FROM orders o "
                                           "JOIN shipments s ON s.order_id = o.id")
    # DuckDB `/` is a float division: no INTEGER_DIVISION there
    assert codes(db, "SELECT COUNT(*) / 7 FROM orders") == []


PG_URL = __import__("os").environ.get("SQLSANITY_PG_URL")


@pytest.mark.skipif(not PG_URL, reason="set SQLSANITY_PG_URL to run Postgres tests")
def test_postgres_traps():
    import sqlite3
    psycopg = pytest.importorskip("psycopg")
    ddl = {
        "customers": "id INT PRIMARY KEY, name TEXT, email TEXT, country TEXT, referred_by INT, created_at TIMESTAMP",
        "products": "id INT PRIMARY KEY, name TEXT, category TEXT, price_cents INT",
        "orders": "id INT PRIMARY KEY, customer_id INT NOT NULL, ordered_at TIMESTAMP, status TEXT, total_cents INT",
        "order_items": "id INT PRIMARY KEY, order_id INT, product_id INT, quantity INT, unit_price_cents INT",
        "shipments": "id INT PRIMARY KEY, order_id INT, carrier TEXT, shipped_at TIMESTAMP",
    }
    src = sqlite3.connect(DB_PATH)
    with psycopg.connect(PG_URL, autocommit=True) as pg:
        for t, d in ddl.items():
            pg.execute(f"DROP TABLE IF EXISTS {t}")
            pg.execute(f"CREATE TABLE {t} ({d})")
            rows = src.execute(f"SELECT * FROM {t}").fetchall()
            with pg.cursor() as cur:
                cur.executemany(f"INSERT INTO {t} VALUES ({','.join(['%s'] * len(rows[0]))})", rows)
    db = sqlsanity.DB(PG_URL)
    for trap in TRAPS:
        assert all(c in codes(db, trap["naive_sql"]) for c in trap["expected"]), trap["id"]
        assert codes(db, trap["correct_sql"]) == [], trap["id"]
    with pytest.raises(Exception):
        db.query("DELETE FROM products")


def test_fanout_not_confirmed_is_only_info(db):
    # the join could duplicate orders, but this filter keeps one shipment per order
    sql = "SELECT SUM(o.total_cents) FROM orders o JOIN shipments s ON s.order_id = o.id WHERE s.id = 1"
    assert codes(db, sql) == []
    assert "FANOUT_AGGREGATE" in codes(db, sql, include_info=True)


def test_fanout_ignores_columns_used_only_in_conditions(db):
    # orders are duplicated, but the summed values come from order_items, which are not
    sql = ("SELECT SUM(CASE WHEN o.status = 'paid' THEN i.quantity ELSE 0 END) FROM orders o "
           "JOIN order_items i ON i.order_id = o.id")
    assert codes(db, sql) == []


def test_integer_division_checks_stored_values(tmp_path):
    import sqlite3
    p = tmp_path / "t.db"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE t (a INTEGER, b INTEGER)")
    con.execute("INSERT INTO t VALUES (180.5, 2)")  # declared INTEGER, stored REAL
    con.commit()
    con.close()
    assert codes(sqlsanity.DB(str(p)), "SELECT SUM(a) / COUNT(b) FROM t") == []
