---
name: sql-sanity
description: Answer questions from a SQL database (SQLite, Postgres, DuckDB, CSV/Parquet files) without silent wrong answers. Use whenever you write or run SQL to compute a number, a list or a report from data, or review a query someone else wrote, to ground the schema and values, decompose the question, and check the query against the real data for join fan-out, NULL traps, unmatched filter values, integer division and date-bound bugs.
---

# SQL sanity: get the number right, not just a query that runs

A query that runs is not a correct answer. The usual failures are silent: a join that
repeats rows and inflates a SUM, a `NOT IN` that matches nothing because of one NULL, a
filter on `'france'` when the data says `'France'`, `37 / 400 = 0`, a date range that
drops the last day. This skill is the procedure for avoiding them, plus a read-only checker
that looks at the query **and the data**.

The checker is `scripts/sqlsanity.py`, next to this file. Run it with
`uv run <this-skill-dir>/scripts/sqlsanity.py ...` (installs its only dependency,
`sqlglot`, on the fly), or `python <this-skill-dir>/scripts/sqlsanity.py ...` after
`pip install sqlglot`. TARGET is a SQLite file, a `.duckdb` file, a CSV/Parquet/JSON file or a
folder of them (needs `duckdb`), or a `postgresql://` URL (needs `psycopg`). It always opens
the database read-only.

## Procedure

### 1. Ground the schema (once per database)

```
sqlsanity.py schema TARGET            # or --tables orders,customers
```

For each table you will use, write down its **grain**: what one row is (one order? one order
line? one parcel?). Note which columns are keys (`PK`, `unique`), which have NULLs, and
whether dates carry a time part. Most wrong answers come from mixing grains.

### 2. Ground every literal value

Before filtering on a value taken from the question (`country = 'France'`,
`status = 'refunded'`, a product name), look at the real values:

```
sqlsanity.py values TARGET customers.country
sqlsanity.py values TARGET products.name --like headphone
```

Use the exact spelling and case found in the data. If the question's value does not exist,
say so instead of returning 0.

### 3. Decompose, then execute the parts

Split the question into 2 to 4 sub-questions, each answerable by a small query, and run each
one before writing the final query (partial execution). For example, "revenue of shipped
orders in December" becomes:
1. Which orders are in December? (count them)
2. Which of those were shipped? (count them: it must be ≤ step 1)
3. Sum their totals.

Check that intermediate counts make sense. If a count grows after a join, rows are being
duplicated.

### 4. Compose and check the final query

```
sqlsanity.py run TARGET "SELECT ..."        # or -f query.sql
```

`run` prints findings, then the result. It exits with code 1 when there is a HIGH finding.

- **HIGH**: the result is almost certainly wrong. Fix the query and run it again. Do not
  report a number from a query with an open HIGH finding.
- **WARN**: fix it, or state in one line why it is safe here.

| Finding | What happened | Typical fix |
|---|---|---|
| FANOUT_AGGREGATE | SUM/AVG/COUNT over a table whose rows the join duplicated | aggregate before joining, or `WHERE EXISTS` |
| FANOUT_COUNT | `COUNT(*)` counts joined rows | `COUNT(DISTINCT key)` |
| DUPLICATE_ROWS | a list repeats entities | `DISTINCT` or `EXISTS` |
| NOT_IN_NULL | `NOT IN (subquery)` with NULLs matches nothing | `NOT EXISTS` |
| EQUALS_NULL | `= NULL` is never true | `IS NULL` |
| VALUE_NOT_FOUND | the literal matches no row (case, typo, spacing) | use the suggested value |
| INTEGER_DIVISION | int / int truncates | `1.0 * a / b` |
| DATE_UPPER_BOUND / DATE_EQUALS | date-only bound on a datetime column | half-open range `>= start AND < next_day` |
| LEFT_JOIN_FILTERED | WHERE on the right table turns LEFT JOIN into INNER | move the filter into `ON` |
| CARTESIAN_JOIN | a table joined without condition | add the condition |
| LIMIT_WITHOUT_ORDER | arbitrary "top N" | add `ORDER BY` |

### 5. Sanity-check the answer itself

Before reporting, do at least one independent check:
- Compare with a simpler query (the same total without the join, the count of the base table).
- Check the order of magnitude (a share between 0 and 1, a revenue below the grand total).
- When the answer is 0 or empty, confirm that it really is (step 2), rather than a broken filter.

### 6. Report

Give the answer first, then the final SQL, the assumptions you made (definition of revenue,
statuses included, time zone, inclusive dates) and the checks you ran. If a HIGH finding
could not be fixed, say that the number is not reliable.

## Notes

- The checker is static analysis plus a few small read-only queries (key uniqueness, NULL
  counts, value lookups). On very large tables, use `--tables` with `schema`, and expect `check`
  to take a few seconds.
- It does not know your business rules (which statuses count as revenue, refunds, time
  zones). Ask, or state your assumption.
