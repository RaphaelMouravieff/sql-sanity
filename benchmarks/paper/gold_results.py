"""Execute the three gold versions of every BIRD dev task once and store result fingerprints.

    python benchmarks/paper/gold_results.py     # writes results/gold_results.csv (resumable)

Columns: task_id, version (old | nov | off24), status, n_rows, n_distinct, set_hash, multiset_hash.
Hashes are SHA-1 of the sorted repr of the rows (as a set, and as a multiset), with floats rounded to
12 significant digits so that equal results from equal databases hash equally.
"""
import csv
import hashlib
import json
import multiprocessing as mp
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import OLD_DB_DIR, OLD_DEV, OUT_DIR, db_path, load_salus, run_sql  # noqa: E402


def norm(v):
    return float(f"{v:.12g}") if isinstance(v, float) else v


def fp(rows):
    rs = sorted(repr(tuple(norm(v) for v in r)) for r in rows)
    h = lambda xs: hashlib.sha1("\n".join(xs).encode()).hexdigest()  # noqa: E731
    return len(rs), len(set(rs)), h(sorted(set(rs))), h(rs)


def init():
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (3 << 30, 3 << 30))


def work(job):
    tid, db_id, golds = job
    out = []
    for v, sql in golds.items():
        rows, err = run_sql(db_path(OLD_DB_DIR, db_id), sql)
        if rows is None:
            out.append((tid, v, err.split(":")[0], "", "", "", ""))
        else:
            out.append((tid, v, "ok", *fp(rows)))
    return out


def main():
    fr, nv = load_salus("frontier"), load_salus("nov_4agent")
    off = json.load(open(OLD_DEV))
    jobs = [(t, fr[t]["db_id"], {"old": fr[t]["gold_sql"], "nov": nv[t]["gold_sql"], "off24": off[t]["SQL"]})
            for t in range(1534)]
    del fr, nv
    out = OUT_DIR / "gold_results.csv"
    done = {int(r["task_id"]) for r in csv.DictReader(open(out)) if r["version"] == "off24"} if out.exists() else set()
    new = not out.exists()
    with open(out, "a", newline="") as fh, mp.Pool(3, initializer=init, maxtasksperchild=50) as pool:
        w = csv.writer(fh)
        if new:
            w.writerow(["task_id", "version", "status", "n_rows", "n_distinct", "set_hash", "multiset_hash"])
        for rows in pool.imap_unordered(work, [j for j in jobs if j[0] not in done]):
            w.writerows(rows)
            fh.flush()


if __name__ == "__main__":
    main()
