"""Execute every gold version and every system prediction on every BIRD dev task (official EX rule).

    python benchmarks/paper/exec_all.py            # writes results/exec.csv, resumable (several hours on 4 cores max)

Gold versions:
  old   = gold of SALUS bird_dev_frontier (identical to SALUS data/query/sqld_dev.json, the pre-2025 release)
  nov   = gold of SALUS bird_dev_nov_4agent (identical to BIRD_1106_dev.json, the November 2025 revision)
  off24 = gold of the official dev.zip served today (dev_20240627)
Databases: OLD_DB_DIR for all (see VERSIONS.md: the November 2025 gold was executed on these files).
Output columns: task_id, system, ex_old, ex_nov, ex_off24, status (ok | error | timeout).
Gold rows are written as system=GOLD:<version> with status of the gold query.
"""
import csv
import gzip
import json
import multiprocessing as mp
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import OLD_DB_DIR, OLD_DEV, OUT_DIR, db_path, ex_match, run_sql  # noqa: E402
from systems import load_predictions  # noqa: E402

DB_ROOT = OLD_DB_DIR


def init():
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (3 << 30, 3 << 30))  # 3 GiB per worker


def work(job):
    tid, db_id, golds, preds = job
    path = db_path(DB_ROOT, db_id)
    gres = {}
    out = []
    for v, sql in golds.items():
        rows, err = run_sql(path, sql)
        gres[v] = rows
        out.append((tid, f"GOLD:{v}", "", "", "", "ok" if err is None else err.split(":")[0]))
    for system, sql in preds.items():
        rows, err = run_sql(path, sql) if sql.strip() else (None, "error: empty")
        out.append((tid, system, *(ex_match(rows, gres[v]) for v in ("old", "nov", "off24")),
                    "ok" if err is None else err.split(":")[0]))
    return out


def main():
    preds, salus = load_predictions()
    off = json.load(open(OLD_DEV))
    jobs = []
    for tid in range(1534):
        fr, nv = salus["frontier"][tid], salus["nov_4agent"][tid]
        assert fr["db_id"] == nv["db_id"] == off[tid]["db_id"]
        golds = {"old": fr["gold_sql"], "nov": nv["gold_sql"], "off24": off[tid]["SQL"]}
        jobs.append((tid, fr["db_id"], golds, {s: p[tid] for s, p in preds.items()}))
    del preds, salus
    OUT_DIR.mkdir(exist_ok=True)
    out = OUT_DIR / "exec.csv"  # resumable: tasks already written are skipped
    done = set()
    if out.exists():
        done = {int(r["task_id"]) for r in csv.DictReader(open(out)) if r["system"] == "GOLD:off24"}
    jobs = [j for j in jobs if j[0] not in done]
    new = not out.exists()
    with open(out, "a", newline="") as fh, mp.Pool(3, initializer=init, maxtasksperchild=20) as pool:
        w = csv.writer(fh)
        if new:
            w.writerow(["task_id", "system", "ex_old", "ex_nov", "ex_off24", "status"])
        for n, rows in enumerate(pool.imap_unordered(work, jobs, chunksize=1), 1):
            rows.sort(key=lambda r: r[1] == "GOLD:off24")  # completion marker last
            w.writerows(rows)
            fh.flush()
            if n % 50 == 0:
                print(n, file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
