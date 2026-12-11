"""Pilot A, step 1: run sql-sanity on every recorded model SQL of SALUS frontier + legacy (8 models x 1,534).

    python benchmarks/paper/pilot_a_scan.py     # writes results/pilot_a_flags.csv.gz

No LLM, no network. Same call as benchmarks/scan_benchmark.py (sqlsanity.check_sql on the dev SQLite files).
Output: task_id, system, n_high, high_codes (sorted, '|'-joined), n_warn, crashed.
"""
import csv
import gzip
import multiprocessing as mp
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent.parent / "plugins/sql-sanity/skills/sql-sanity/scripts"))
import sqlsanity  # noqa: E402
from common import OLD_DB_DIR, OUT_DIR, db_path, load_salus  # noqa: E402

_dbs = {}


def work(job):
    tid, db_id, items = job
    if db_id not in _dbs:
        _dbs[db_id] = sqlsanity.DB(db_path(OLD_DB_DIR, db_id))
    out = []
    for system, sql in items:
        try:
            fs = sqlsanity.check_sql(_dbs[db_id], sql) if sql.strip() else []
            high = sorted({f.code for f in fs if f.severity == "HIGH"})
            out.append((tid, system, sum(f.severity == "HIGH" for f in fs), "|".join(high),
                        sum(f.severity == "WARN" for f in fs), 0))
        except Exception:  # noqa: BLE001
            out.append((tid, system, 0, "", 0, 1))
    return out


def main():
    jobs = {}
    for name in ("frontier", "legacy"):
        for tid, t in load_salus(name).items():
            j = jobs.setdefault(tid, (tid, t["db_id"], []))
            for agent, a in t["agents"].items():
                j[2].append((f"{name}:{agent}", (a or {}).get("sql") or ""))
    OUT_DIR.mkdir(exist_ok=True)
    procs = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    with gzip.open(OUT_DIR / "pilot_a_flags.csv.gz", "wt", newline="") as fh, mp.Pool(procs) as pool:
        w = csv.writer(fh)
        w.writerow(["task_id", "system", "n_high", "high_codes", "n_warn", "crashed"])
        for i, rows in enumerate(pool.imap_unordered(work, sorted(jobs.values()), chunksize=4)):
            w.writerows(rows)
            if i % 100 == 0:
                print(i, file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
