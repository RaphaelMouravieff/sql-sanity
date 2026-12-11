"""Pilot A: does sql-sanity catch wrong *model* SQL? Reads results/exec.csv and results/pilot_a_flags.csv.gz.

    python benchmarks/paper/pilot_a.py     # writes results/pilot_a.csv, pilot_a_by_code.csv, pilot_a_summary.json

Wrong prediction = official EX = 0 against the gold of the same version the models were prompted with
(SALUS frontier gold, "old"). Flag = at least one HIGH finding. Recall = flagged wrong / all wrong;
precision = flagged wrong / all flagged. Reported with all HIGH codes and without PARSE_ERROR
(sqlglot could not parse the SQL: not a semantic check).\nBaseline: the prediction's recorded result (SALUS) is empty, all NULL, or an error; and sql-sanity alerts on\npredictions whose result is not empty (what the tool adds beyond that trivial check).
Pre-registered rule: GO if recall >= 5% with precision >= 0.7 on at least half of the models; STOP if recall < 2%.
Special case: on the 56 gold errors confirmed by hand (benchmarks/high_findings_reviewed.csv, official dev.zip),
how many models return exactly the gold's (wrong) result (EX = 1 against that gold).
"""
import json
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import OUT_DIR, load_salus  # noqa: E402


def recorded_empty():
    """Trivial baseline from SALUS recorded executions: prediction returned no row, only NULLs, or an error."""
    out = []
    for name in ("frontier", "legacy"):
        for tid, t in load_salus(name).items():
            for agent, a in t["agents"].items():
                r = (a or {}).get("result") or {}
                rows = r.get("rows") or []
                empty = bool(r.get("error")) or not rows or all(v is None for row in rows for v in row)
                out.append({"task_id": tid, "system": f"{name}:{agent}", "baseline_empty": empty})
    return pd.DataFrame(out)


def stats(g, flag):
    wrong = g.ex_old == 0
    tp = (wrong & flag).sum()
    return {"n": len(g), "wrong": int(wrong.sum()), "flagged": int(flag.sum()), "flagged_wrong": int(tp),
            "recall": round(tp / wrong.sum(), 4) if wrong.sum() else None,
            "precision": round(tp / flag.sum(), 4) if flag.sum() else None}


def main():
    ex = pd.read_csv(OUT_DIR / "exec.csv")
    fl = pd.read_csv(OUT_DIR / "pilot_a_flags.csv.gz").fillna({"high_codes": ""})
    d = fl.merge(ex, on=["task_id", "system"], how="left", validate="one_to_one")
    assert d.ex_old.notna().all()
    d["codes"] = d.high_codes.str.split("|").apply(lambda c: [x for x in c if x])
    d["flag_all"] = d.codes.str.len() > 0
    d["flag_sem"] = d.codes.apply(lambda c: any(x != "PARSE_ERROR" for x in c))
    d = d.merge(recorded_empty(), on=["task_id", "system"], how="left", validate="one_to_one")
    d["baseline_empty"] = d.baseline_empty.fillna(False).astype(bool)
    d["flag_sem_not_empty"] = d.flag_sem & ~d.baseline_empty  # what sql-sanity adds beyond the empty-result check
    d["flag_sem_or_empty"] = d.flag_sem | d.baseline_empty
    rows, summary = [], {}
    for variant in ("flag_all", "flag_sem", "baseline_empty", "flag_sem_not_empty", "flag_sem_or_empty"):
        per = []
        for s, g in d.groupby("system"):
            r = {"variant": variant, "system": s, **stats(g, g[variant])}
            rows.append(r)
            per.append(r)
        per = [r for r in per if r["system"] != "legacy:gpt4o_old"]  # same SQL as frontier:gpt4o
        go = sum((r["recall"] or 0) >= .05 and (r["precision"] or 0) >= .7 for r in per)
        summary[variant] = {"models": len(per), "models_meeting_go": go,
                            "decision": "GO" if go >= len(per) / 2 else ("STOP" if all((r["recall"] or 0) < .02 for r in per) else "neither"),
                            "pooled": stats(d, d[variant])}
    pd.DataFrame(rows).to_csv(OUT_DIR / "pilot_a.csv", index=False)
    byc = []
    for code in sorted({c for cs in d.codes for c in cs}):
        f = d.codes.apply(lambda cs: code in cs)
        byc.append({"code": code, **stats(d, f), "of_which_result_not_empty": int((f & ~d.baseline_empty).sum()),
                    **{f"not_empty_{k}": v for k, v in stats(d, f & ~d.baseline_empty).items() if k in ("flagged_wrong", "precision")}})
    pd.DataFrame(byc).to_csv(OUT_DIR / "pilot_a_by_code.csv", index=False)
    rev = pd.read_csv(HERE.parent / "high_findings_reviewed.csv")
    bad = set(rev[(rev.benchmark == "bird_dev") & (rev.verdict == "wrong_answer")]["index"])
    assert len(bad) == 56
    sub = ex[ex.task_id.isin(bad) & ~ex.system.str.startswith("GOLD:")]
    rep = sub.groupby("task_id").ex_off24.sum()
    summary["confirmed_gold_errors_56"] = {
        "systems": int(sub.system.nunique()),
        "tasks_where_at_least_one_system_reproduces_wrong_gold": int((rep > 0).sum()),
        "mean_systems_reproducing": round(rep.mean(), 2),
        "per_system_reproduction_count": sub.groupby("system").ex_off24.sum().astype(int).to_dict(),
        "distribution_n_systems_reproducing": rep.value_counts().sort_index().astype(int).to_dict()}
    rep.rename("n_systems_matching_wrong_gold").to_csv(OUT_DIR / "pilot_a_gold_errors_reproduced.csv")
    json.dump(summary, open(OUT_DIR / "pilot_a_summary.json", "w"), indent=1, default=int)
    print(pd.DataFrame(rows).to_string(index=False))
    print(pd.DataFrame(byc).to_string(index=False))
    print(json.dumps(summary, indent=1, default=int))


if __name__ == "__main__":
    main()
