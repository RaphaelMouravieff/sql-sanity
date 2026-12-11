"""Pilot B: agreement between two gold-SQL audits of BIRD dev (real execution, no LLM).

    python benchmarks/paper/pilot_b.py      # writes results/pilot_b.csv and results/pilot_b_summary.json

Audit 1, SALUS BIRD-Clean-xs (src/data/ground_truth/BIRD_CLEAN_xs.csv): label 0 = erroneous.
Audit 2, Jin et al. Arcwise-Plat-SQL (data/arcwise_plat_sql_only_with_diff.json): a task is "error" when the
corrected SQL returns a different result than the original gold (official EX rule: set of rows), executed
on the full BIRD dev databases (primary) and on the Mini-Dev databases (sensitivity).
Original gold = SALUS frontier gold (the version BIRD-Clean-xs labels). Tasks whose Arcwise question differs
from that version's question (Mini-Dev rewording, 88 tasks) are flagged reworded=1 and reported apart.
"""
import csv
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import JIN_DIR, NEW_DB_DIR, OLD_DB_DIR, OUT_DIR, SALUS_DIR, db_path, ex_match, load_salus, run_sql  # noqa: E402


def kappa(a, b):
    n = len(a)
    if n == 0:
        return float("nan")
    po = sum(x == y for x, y in zip(a, b)) / n
    pa, pb = sum(a) / n, sum(b) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    return (po - pe) / (1 - pe) if pe < 1 else float("nan")


def boot_kappa(a, b, reps=2000, seed=0):
    rng = random.Random(seed)
    n = len(a)
    ks = sorted(kappa(*zip(*[(a[i], b[i]) for i in (rng.randrange(n) for _ in range(n))])) for _ in range(reps))
    ks = [k for k in ks if k == k]
    return ks[int(0.025 * len(ks))], ks[int(0.975 * len(ks)) - 1]


def main():
    norm = lambda s: " ".join((s or "").split())  # noqa: E731
    fr = load_salus("frontier")
    gt = {int(r["query_id"]): r for r in csv.DictReader(open(SALUS_DIR / "src/data/ground_truth/BIRD_CLEAN_xs.csv"))}
    rs = {int(r["query_id"]) for r in csv.DictReader(open(SALUS_DIR / "src/data/ground_truth/GT_RS_200.csv"))}
    arc = {int(x["question_id"]): x for x in json.load(open(JIN_DIR / "data/arcwise_plat_sql_only_with_diff.json"))}
    rows = []
    for tid in sorted(set(gt) & set(arc)):
        t, a = fr[tid], arc[tid]
        rec = {"task_id": tid, "db_id": t["db_id"], "in_GT_RS_200": int(tid in rs),
               "reworded": int(norm(a["question"]) != norm(t["question"])),
               "salus_error": int(gt[tid]["label"] == "0"), "salus_error_type": gt[tid]["error_type"]}
        for tag, root in (("full", OLD_DB_DIR), ("minidev", NEW_DB_DIR)):
            g, ge = run_sql(db_path(root, t["db_id"]), t["gold_sql"])
            c, ce = run_sql(db_path(root, t["db_id"]), a["SQL"])
            rec[f"arcwise_error_{tag}"] = int(not ex_match(c, g)) if ge is None and ce is None else int(ge is not None)
            rec[f"exec_status_{tag}"] = f"gold:{(ge or 'ok').split(':')[0]}/fix:{(ce or 'ok').split(':')[0]}"
        rec["arcwise_sql_text_changed"] = int(norm(a["SQL"]).rstrip(";") != norm(t["gold_sql"]).rstrip(";"))
        rec["question"] = t["question"]
        rows.append(rec)
    OUT_DIR.mkdir(exist_ok=True)
    with open(OUT_DIR / "pilot_b.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    summ = {}
    for tag in ("full", "minidev"):
        for subset, cond in (("all_common", lambda r: True), ("not_reworded", lambda r: not r["reworded"]),
                             ("GT_RS_200", lambda r: r["in_GT_RS_200"]),
                             ("GT_RS_200_not_reworded", lambda r: r["in_GT_RS_200"] and not r["reworded"])):
            sub = [r for r in rows if cond(r)]
            a = [r["salus_error"] for r in sub]
            b = [r[f"arcwise_error_{tag}"] for r in sub]
            lo, hi = boot_kappa(a, b) if sub else (None, None)
            summ[f"{tag}/{subset}"] = {
                "n": len(sub), "kappa": round(kappa(a, b), 3), "kappa_95ci": [round(lo, 3), round(hi, 3)],
                "salus_error_rate": round(sum(a) / len(sub), 3), "arcwise_error_rate": round(sum(b) / len(sub), 3),
                "both_error": sum(x and y for x, y in zip(a, b)), "salus_only": sum(x and not y for x, y in zip(a, b)),
                "arcwise_only": sum(y and not x for x, y in zip(a, b)), "both_correct": sum(not x and not y for x, y in zip(a, b))}
    json.dump(summ, open(OUT_DIR / "pilot_b_summary.json", "w"), indent=1)
    print(json.dumps(summ, indent=1))


if __name__ == "__main__":
    main()
