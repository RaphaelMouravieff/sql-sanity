"""Priority 1: does the BIRD version change the leaderboard? Reads results/exec.csv (exec_all.py).

    python benchmarks/paper/priority1.py    # writes results/ranking_versions_<set>.csv + results/priority1_summary_<set>.json

For every system: execution accuracy (official rule) against the pre-2025 gold ("old", SALUS frontier),
the November 2025 revision ("nov") and, for reference, the official dev.zip served today ("off24").
Rank per version (1 = best, average rank for ties), Kendall tau-b between versions, and 95% bootstrap
intervals (2,000 resamples of tasks, seed 0) for accuracies, accuracy changes and tau.
Subsets: all 1,534 tasks, and without the 89 tasks whose question was replaced
(difflib.SequenceMatcher ratio between old and November question < 0.5; reproduces pilot/v3.py's count).
"""
import difflib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import kendalltau, rankdata

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import OUT_DIR, load_salus  # noqa: E402

REPS, SEED = 2000, 0


def replaced_tasks():
    fr, nv = load_salus("frontier"), load_salus("nov_4agent")
    sim = {t: difflib.SequenceMatcher(None, fr[t]["question"], nv[t]["question"]).ratio() for t in fr}
    return {t for t, s in sim.items() if s < 0.5}, sim


def main():
    ex = pd.read_csv(OUT_DIR / "exec.csv")
    # legacy:gpt4o_old holds exactly the same 1,534 SQL strings as frontier:gpt4o: counted once
    ex = ex[~ex.system.str.startswith("GOLD:") & (ex.system != "legacy:gpt4o_old")]
    assert ex.groupby("system").task_id.nunique().eq(1534).all()
    replaced, sim = replaced_tasks()
    assert len(replaced) == 89, len(replaced)
    pd.Series(sorted(replaced), name="task_id").to_csv(OUT_DIR / "replaced_questions_89.csv", index=False)
    run_all(ex, replaced, "all_20_systems")
    # nov:* were prompted with the November questions, all others with the old ones: compare like with like
    run_all(ex[~ex.system.str.startswith("nov:")], replaced, "16_old_prompt_systems")
    pd.concat([pd.read_csv(OUT_DIR / f"ranking_versions_{s}.csv") for s in ("all_20_systems", "16_old_prompt_systems")]
              ).to_csv(OUT_DIR / "ranking_versions.csv", index=False)


def run_all(ex, replaced, sysset):
    systems = sorted(ex.system.unique())
    mats = {v: ex.pivot(index="task_id", columns="system", values=f"ex_{v}")[systems].to_numpy(float)
            for v in ("old", "nov", "off24")}
    tasks = np.array(sorted(ex.task_id.unique()))
    rng = np.random.default_rng(SEED)
    out_rows, summary = [], {}
    for subset, keep in (("all", np.ones(len(tasks), bool)), ("no_replaced_89", ~np.isin(tasks, list(replaced)))):
        M = {v: m[keep] for v, m in mats.items()}
        n = keep.sum()
        acc = {v: m.mean(0) for v, m in M.items()}
        rank = {v: rankdata(-a, method="average") for v, a in acc.items()}
        idx = rng.integers(0, n, size=(REPS, n))
        boot = {v: np.stack([m[i].mean(0) for i in idx]) for v, m in M.items()}
        for j, s in enumerate(systems):
            row = {"system_set": sysset, "subset": subset, "n_tasks": int(n), "system": s}
            for v in ("old", "nov", "off24"):
                lo, hi = np.percentile(boot[v][:, j], [2.5, 97.5])
                row.update({f"ex_{v}": round(acc[v][j] * 100, 2), f"ex_{v}_lo": round(lo * 100, 2),
                            f"ex_{v}_hi": round(hi * 100, 2), f"rank_{v}": rank[v][j]})
            d = (boot["nov"][:, j] - boot["old"][:, j]) * 100
            row.update({"delta_nov_minus_old": round((acc["nov"][j] - acc["old"][j]) * 100, 2),
                        "delta_lo": round(np.percentile(d, 2.5), 2), "delta_hi": round(np.percentile(d, 97.5), 2),
                        "rank_change_old_to_nov": rank["old"][j] - rank["nov"][j]})
            out_rows.append(row)
        s = {}
        for a, b in (("old", "nov"), ("old", "off24"), ("off24", "nov")):
            tau = kendalltau(acc[a], acc[b]).statistic
            bt = [kendalltau(boot[a][r], boot[b][r]).statistic for r in range(REPS)]
            # pairs whose order flips and whose bootstrap shows the flip in > 95% of resamples
            s[f"tau_{a}_vs_{b}"] = {"tau": round(tau, 3), "ci95": [round(x, 3) for x in np.percentile(bt, [2.5, 97.5])]}
        flips = []
        for i in range(len(systems)):
            for k in range(i + 1, len(systems)):
                do, dn = acc["old"][i] - acc["old"][k], acc["nov"][i] - acc["nov"][k]
                if do * dn < 0:
                    pn = np.mean(np.sign(boot["nov"][:, i] - boot["nov"][:, k]) == np.sign(dn))
                    po = np.mean(np.sign(boot["old"][:, i] - boot["old"][:, k]) == np.sign(do))
                    flips.append({"a": systems[i], "b": systems[k], "old_gap": round(do * 100, 2),
                                  "nov_gap": round(dn * 100, 2), "boot_conf_old": round(po, 3), "boot_conf_nov": round(pn, 3)})
        s["n_systems"] = len(systems)
        s["order_flips_old_to_nov"] = len(flips)
        s["order_flips_confident_both_95"] = sum(f["boot_conf_old"] >= .95 and f["boot_conf_nov"] >= .95 for f in flips)
        s["flips"] = flips
        summary[subset] = s
    df = pd.DataFrame(out_rows)
    df.to_csv(OUT_DIR / f"ranking_versions_{sysset}.csv", index=False)
    json.dump(summary, open(OUT_DIR / f"priority1_summary_{sysset}.json", "w"), indent=1, default=float)
    pd.set_option("display.width", 250)
    print(sysset)
    print(df[["subset", "system", "ex_old", "ex_nov", "ex_off24", "rank_old", "rank_nov", "delta_nov_minus_old",
              "delta_lo", "delta_hi"]].to_string(index=False))
    print(json.dumps({k: {kk: vv for kk, vv in v.items() if kk != "flips"} for k, v in summary.items()}, indent=1, default=float))


if __name__ == "__main__":
    main()
