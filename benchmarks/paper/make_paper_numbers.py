"""Every number of the paper (v4), from one command. No API call, fixed seeds.

    python benchmarks/paper/make_paper_numbers.py
        -> results/paper_numbers.json, results/table1.tex, results/table2.tex
        -> prints every check against PAPER_V4 (expected values) and lists the ones that differ

Inputs: results/exec.csv (exec_all.py), results/gold_results.csv (gold_results.py), results/pilot_b.csv
(pilot_b.py), SALUS ground truth (GT_RS_200.csv, GT_RS_200_nov_bird.csv, BIRD_CLEAN_xs.csv), SALUS
processed_query/*.json.gz and reports/predictions/frontier.csv, benchmarks/high_findings_reviewed.csv.

Definitions
* 16 systems: exec.csv minus nov:* (prompted with other questions) and legacy:gpt4o_old (same SQL as frontier:gpt4o).
  Groups: BIRD-specific = jin:* ; general = frontier:* and legacy:*.
* 200 tasks = GT_RS_200 (132 correct, 68 erroneous; label 0 = erroneous). Predictions are scored with the official
  rule against the gold the models saw (SALUS frontier, ex_old). On an erroneous task EX = 1 means the prediction
  matches the wrong gold ("match rate").
* 56 = gold errors confirmed by hand (high_findings_reviewed.csv, official dev.zip): reproduced = EX 1 against that gold.
* Gap = mean(BIRD-specific) - mean(general), in points.
"""
import csv
import itertools
import json
import math
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import OUT_DIR, SALUS_DIR, load_salus  # noqa: E402

SEED = 0
GT = SALUS_DIR / "src/data/ground_truth"
FINE_TUNED = ("jin:CSC-SQL-32B", "jin:CSC-SQL-7B", "jin:CodeS-15B+ev", "jin:CodeS-7B+ev")
PROMPT_PIPELINES = ("jin:TA-SQL", "jin:GSR", "jin:RSL-SQL-gpt4o", "jin:RSL-SQL-deepseek", "jin:DAIL-SQL-gpt4")
RELABEL_DIR = Path("/mnt/project-files/paper1-sql-sanity/relabel")

# Values printed in draft v4 (key -> value). Filled from the PDF; a key missing here is reported as "not checked".
PAPER_V4 = {
    "n_tasks.correct": 132, "n_tasks.erroneous": 68, "n_confirmed_errors": 56,
    "revision.erroneous_nov": 69,
    "revision.same_result_on_56": 27,
    "sqlsanity.high_on_68": 3, "sqlsanity.bird_clean_xs_flagged": 22, "sqlsanity.bird_clean_xs_flagged_erroneous": 22,
    "sqlsanity.salus_frontier_f1": 0.919, "sqlsanity.salus_frontier_plus_sqlsanity_f1": 0.926,
    "robustness.n_gold_duplicate_rows": 13,
}
TOL = 0.1


# ---------------------------------------------------------------- data
def load():
    ex = pd.read_csv(OUT_DIR / "exec.csv")
    ex = ex[~ex.system.str.startswith(("GOLD:", "nov:")) & (ex.system != "legacy:gpt4o_old")]
    systems = sorted(ex.system.unique())
    assert len(systems) == 16, systems
    piv = {c: ex.pivot(index="task_id", columns="system", values=c)[systems] for c in ("ex_old", "ex_nov", "ex_off24")}
    status = ex.pivot(index="task_id", columns="system", values="status")[systems]
    rs = {int(r["query_id"]): int(r["label"]) for r in csv.DictReader(open(GT / "GT_RS_200.csv"))}
    rsn = {int(r["query_id"]): int(r["label"]) for r in csv.DictReader(open(GT / "GT_RS_200_nov_bird.csv"))}
    xs = {int(r["query_id"]): r for r in csv.DictReader(open(GT / "BIRD_CLEAN_xs.csv"))}
    rev = pd.read_csv(HERE.parent / "high_findings_reviewed.csv")
    rev = rev[rev.benchmark == "bird_dev"]
    gold = pd.read_csv(OUT_DIR / "gold_results.csv").set_index(["task_id", "version"])
    return dict(systems=systems, piv=piv, status=status, rs=rs, rsn=rsn, xs=xs, rev=rev, gold=gold)


def group_mask(systems, members=None):
    members = members or [s for s in systems if s.startswith("jin:")]
    return np.array([s in members for s in systems])


def gap(M, g):
    """M: tasks x systems (0/1), g: bool mask of the 'BIRD-specific' side. Points."""
    per = M.mean(0) * 100
    return per[g].mean() - per[~g].mean()


def rgap(x, nd=2):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), nd)


def boot_tasks(M, g, reps=2000, seed=SEED):
    rng = np.random.default_rng(seed)
    n = M.shape[0]
    v = [gap(M[rng.integers(0, n, n)], g) for _ in range(reps)]
    return [rgap(np.percentile(v, 2.5)), rgap(np.percentile(v, 97.5))]


def boot_crossed(M, g, reps=4000, seed=SEED):
    """Resample tasks, and systems within each group, independently."""
    rng = np.random.default_rng(seed)
    n = M.shape[0]
    a, b = np.where(g)[0], np.where(~g)[0]
    v = []
    for _ in range(reps):
        Mt = M[rng.integers(0, n, n)]
        sa, sb = rng.choice(a, len(a)), rng.choice(b, len(b))
        v.append(Mt[:, sa].mean() * 100 - Mt[:, sb].mean() * 100)
    return [rgap(np.percentile(v, 2.5)), rgap(np.percentile(v, 97.5))]


def perm_exact(per, g):
    """Exact permutation test on system means: every split of the 16 systems with the same group sizes."""
    obs = per[g].mean() - per[~g].mean()
    k, n = g.sum(), len(per)
    ge = ab = tot = 0
    for idx in itertools.combinations(range(n), k):
        m = np.zeros(n, bool)
        m[list(idx)] = True
        d = per[m].mean() - per[~m].mean()
        ge += d >= obs - 1e-12
        ab += abs(d) >= abs(obs) - 1e-12
        tot += 1
    return {"observed_gap": rgap(obs), "n_permutations": tot, "p_one_sided": round(ge / tot, 4),
            "p_two_sided": round(ab / tot, 4)}


def kappa(a, b):
    a, b = np.asarray(a, float), np.asarray(b, float)
    po = (a == b).mean()
    pe = a.mean() * b.mean() + (1 - a.mean()) * (1 - b.mean())
    return (po - pe) / (1 - pe) if pe < 1 else float("nan")


def kappa_ci(a, b, reps=2000, seed=SEED):
    rng = np.random.default_rng(seed)
    a, b = np.asarray(a), np.asarray(b)
    v = [kappa(a[i], b[i]) for i in (rng.integers(0, len(a), len(a)) for _ in range(reps))]
    v = [x for x in v if not math.isnan(x)]
    return [round(np.percentile(v, 2.5), 3), round(np.percentile(v, 97.5), 3)]


def wilson(k, n, z=1.959964):
    p = k / n
    c = (p + z * z / (2 * n)) / (1 + z * z / n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [round(c - h, 4), round(c + h, 4)]


# ---------------------------------------------------------------- sections
def table1(D):
    sy, P, rs = D["systems"], D["piv"]["ex_old"], D["rs"]
    ok = [t for t, l in rs.items() if l == 1]
    er = [t for t, l in rs.items() if l == 0]
    c56 = sorted(set(D["rev"][D["rev"].verdict == "wrong_answer"]["index"]))
    assert len(ok) == 132 and len(er) == 68 and len(c56) == 56
    rows = []
    for s in sy:
        rows.append({"system": s, "group": "BIRD-specific" if s.startswith("jin:") else "general",
                     "ex_dev": round(P[s].mean() * 100, 1), "ex_132": round(P.loc[ok, s].mean() * 100, 1),
                     "match_68": round(P.loc[er, s].mean() * 100, 1),
                     "reproduced_56": int(D["piv"]["ex_off24"].loc[c56, s].sum())})
    df = pd.DataFrame(rows)
    means = df.groupby("group")[["ex_dev", "ex_132", "match_68", "reproduced_56"]].mean().round(1)
    return df, means, ok, er, c56


def gaps_section(D, ok, er, c56):
    sy = D["systems"]
    g = group_mask(sy)
    M = {"68": D["piv"]["ex_old"].loc[er].to_numpy(float), "132": D["piv"]["ex_old"].loc[ok].to_numpy(float),
         "56": D["piv"]["ex_off24"].loc[c56].to_numpy(float)}
    out = {}
    for k, m in M.items():
        out[k] = {"gap": rgap(gap(m, g)), "boot_tasks_2000": boot_tasks(m, g), "boot_crossed_4000": boot_crossed(m, g),
                  "permutation": perm_exact(m.mean(0) * 100, g)}
    # decomposition of the EX gap on the 200 tasks
    g132, g68 = gap(M["132"], g), gap(M["68"], g)
    out["decomposition_200"] = {"ex_gap_200": rgap(132 / 200 * g132 + 68 / 200 * g68),
                                "correct_part": rgap(132 / 200 * g132), "erroneous_part": rgap(68 / 200 * g68)}
    return out, M, g


def table2(D, ok, er, c56, M, g):
    sy, xs, P = D["systems"], D["xs"], D["piv"]["ex_old"]
    rob = {}
    # by error type (BIRD-Clean-xs categories)
    for cat in sorted({xs[t]["error_type"] for t in er}):
        ts = [t for t in er if xs[t]["error_type"] == cat]
        rob[f"type:{cat}"] = {"n": len(ts), "gap": rgap(gap(P.loc[ts].to_numpy(float), g))}
    ts = [t for t in er if xs[t]["error_type"] not in ("Query Ambiguity", "Incorrect Evidence")]
    rob["without_ambiguity_and_evidence"] = {"n": len(ts), "gap": rgap(gap(P.loc[ts].to_numpy(float), g))}
    # gold with duplicate rows (multiset != set), frontier gold
    gl = D["gold"].xs("old", level="version")
    dup = [t for t in rs_ids(D) if gl.loc[t, "status"] == "ok" and gl.loc[t, "n_rows"] != gl.loc[t, "n_distinct"]]
    rob["n_gold_duplicate_rows_on_200"] = len(dup)
    rob["n_gold_duplicate_rows"] = len([t for t in er if t in dup])  # on the 68 erroneous tasks
    ts = [t for t in er if t not in dup]
    rob["without_duplicate_row_golds"] = {"n": len(ts), "gap": rgap(gap(P.loc[ts].to_numpy(float), g))}
    # only predictions that executed: per system, match rate over its executed predictions
    st = D["status"].loc[er]
    per = np.array([P.loc[er, s][st[s] == "ok"].mean() * 100 for s in sy])
    rob["executed_only"] = {"gap": rgap(per[g].mean() - per[~g].mean())}
    gen = ~g
    for name, members in (("fine_tuned_vs_general", FINE_TUNED), ("prompt_pipelines_vs_general", PROMPT_PIPELINES)):
        keep = np.array([s in members for s in sy]) | gen
        m = M["68"][:, keep]
        gg = np.array([s in members for s in np.array(sy)[keep]])
        rob[name] = {"n_systems": int(gg.sum()), "gap": rgap(gap(m, gg)), "boot_tasks_2000": boot_tasks(m, gg)}
    loo = [gap(np.delete(M["68"], i, 1), np.delete(g, i)) for i in range(len(sy))]
    rob["leave_one_system_out"] = {"min": rgap(min(loo)), "max": rgap(max(loo))}
    # regression: match_68 ~ 1 + bird_specific + ex_132 (OLS over the 16 systems)
    y, x1, x2 = M["68"].mean(0) * 100, g.astype(float), M["132"].mean(0) * 100
    X = np.column_stack([np.ones_like(y), x1, x2])
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    res = y - X @ beta
    se = np.sqrt(np.diag(res @ res / (len(y) - 3) * np.linalg.inv(X.T @ X)))
    rob["regression_control_ex132"] = {"coef_bird_specific": rgap(beta[1]), "se": rgap(se[1]),
                                       "coef_ex132": rgap(beta[2], 3)}
    # evidence use: tasks whose question has a non-empty evidence string vs. not (provisional definition)
    fr = load_salus("frontier")
    ev = [t for t in er if (fr[t].get("evidence") or "").strip()]
    rob["evidence_control"] = {"definition": "provisional: erroneous tasks with non-empty evidence",
                               "n": len(ev), "gap": rgap(gap(P.loc[ev].to_numpy(float), g))}
    # Arcwise labels instead of SALUS labels, on the common tasks of the 200
    pb = pd.read_csv(OUT_DIR / "pilot_b.csv").set_index("task_id")
    common = [t for t in rs_ids(D) if t in pb.index]
    a_err = [t for t in common if pb.loc[t, "arcwise_error_full"] == 1]
    a_ok = [t for t in common if pb.loc[t, "arcwise_error_full"] == 0]
    rob["arcwise_labels"] = {"n_common": len(common), "n_erroneous": len(a_err), "n_correct": len(a_ok),
                             "gap_erroneous": rgap(gap(P.loc[a_err].to_numpy(float), g)),
                             "gap_correct": rgap(gap(P.loc[a_ok].to_numpy(float), g))}
    # COUNT(DISTINCT) on the 56: share of predictions using COUNT(DISTINCT ...) per group (provisional definition)
    from systems import load_predictions
    preds, _ = load_predictions()
    cd = np.array([[bool(re.search(r"count\s*\(\s*distinct", preds[s][t] or "", re.I)) for s in sy] for t in c56], float)
    rob["count_distinct_on_56"] = {"definition": "provisional: share of predictions with COUNT(DISTINCT) on the 56",
                                   "bird_specific": rgap(cd[:, g].mean() * 100), "general": rgap(cd[:, ~g].mean() * 100)}
    return rob


def rs_ids(D):
    return sorted(D["rs"])


def revision(D, g):
    rs, rsn, sy = D["rs"], D["rsn"], D["systems"]
    out = {"erroneous_old": sum(v == 0 for v in rs.values()), "erroneous_nov": sum(v == 0 for v in rsn.values())}
    out["corrected"] = sum(rs[t] == 0 and rsn[t] == 1 for t in rs)
    out["remaining"] = sum(rs[t] == 0 and rsn[t] == 0 for t in rs)
    out["introduced"] = sum(rs[t] == 1 and rsn[t] == 0 for t in rs)
    er_n = [t for t in rsn if rsn[t] == 0]
    m = D["piv"]["ex_nov"].loc[er_n].to_numpy(float)
    out["gap_on_nov_erroneous"] = {"n": len(er_n), "gap": rgap(gap(m, g)), "boot_tasks_2000": boot_tasks(m, g)}
    gd = D["gold"]
    fr, nv = load_salus("frontier"), load_salus("nov_4agent")
    ids = rs_ids(D)
    expert = [int(rs[t] == 0) for t in ids]
    norm = lambda s: " ".join(s.split()).rstrip(";")  # noqa: E731
    for name, col in (("multiset", "multiset_hash"), ("set", "set_hash")):
        mod = [int(gd.loc[(t, "old"), col] != gd.loc[(t, "nov"), col] or gd.loc[(t, "old"), "status"] != gd.loc[(t, "nov"), "status"]) for t in ids]
        out[f"kappa_modified_{name}"] = {"n_modified": sum(mod), "kappa": round(kappa(mod, expert), 3), "ci95": kappa_ci(mod, expert)}
    mod = [int(norm(fr[t]["gold_sql"]) != norm(nv[t]["gold_sql"])) for t in ids]
    out["kappa_modified_sql_text"] = {"n_modified": sum(mod), "kappa": round(kappa(mod, expert), 3), "ci95": kappa_ci(mod, expert)}
    c56 = sorted(set(D["rev"][D["rev"].verdict == "wrong_answer"]["index"]))
    out["same_result_on_56"] = sum(gd.loc[(t, "off24"), "multiset_hash"] == gd.loc[(t, "nov"), "multiset_hash"] for t in c56)
    out["same_set_result_on_56"] = sum(gd.loc[(t, "off24"), "set_hash"] == gd.loc[(t, "nov"), "set_hash"] for t in c56)
    p1 = json.load(open(OUT_DIR / "priority1_summary_16_old_prompt_systems.json"))
    out["kendall_tau_fixed_predictions"] = {k: p1[k]["tau_old_vs_nov"] for k in ("all", "no_replaced_89")}
    return out


def sqlsanity_section(D, er):
    rev, xs = D["rev"], D["xs"]
    high = set(rev["index"])
    k = len(high & set(er))
    flagged = high & set(xs)
    pred = {int(r["task_id"]): int(r["predicted_label"]) for r in csv.DictReader(open(SALUS_DIR / "reports/predictions/frontier.csv"))}

    def f1(flag):
        y = {t: xs[t]["label"] == "0" for t in xs}
        tp = sum(flag(t) and y[t] for t in xs)
        fp = sum(flag(t) and not y[t] for t in xs)
        fn = sum(not flag(t) and y[t] for t in xs)
        return round(2 * tp / (2 * tp + fp + fn), 4)
    return {"high_on_68": k, "high_on_68_rate": round(k / 68, 4), "high_on_68_wilson95": wilson(k, 68),
            "bird_clean_xs_flagged": len(flagged), "bird_clean_xs_flagged_erroneous": sum(xs[t]["label"] == "0" for t in flagged),
            "salus_frontier_f1": f1(lambda t: pred[t] == 0),
            "salus_frontier_plus_sqlsanity_f1": f1(lambda t: pred[t] == 0 or t in high)}


def relabel_section():
    key = RELABEL_DIR / "cle_NE_PAS_OUVRIR_avant_la_fin.csv"
    sheets = sorted(RELABEL_DIR.glob("feuille_*_rempli.csv")) if RELABEL_DIR.exists() else []
    if not key.exists() or not sheets:
        return {"status": "skipped: relabel files not found"}
    k = pd.read_csv(key)
    out = {}
    for f in sheets:
        s = pd.read_csv(f)
        idc = [c for c in s.columns if c in k.columns and "id" in c.lower()][0]
        lab = [c for c in s.columns if c in k.columns and c != idc][0]
        m = s.merge(k, on=idc, suffixes=("_rater", "_key")).dropna(subset=[f"{lab}_rater", f"{lab}_key"])
        a, b = m[f"{lab}_rater"].astype(int), m[f"{lab}_key"].astype(int)
        out[f.name] = {"n": len(m), "kappa": round(kappa(a, b), 3), "ci95": kappa_ci(a, b)}
    return out


# ---------------------------------------------------------------- LaTeX
def tex_table1(df, means):
    lines = [r"\begin{tabular}{llrrrr}", r"\toprule",
             r"System & Group & EX dev & EX 132 correct & Match 68 erroneous & Reproduced /56 \\", r"\midrule"]
    for _, r in df.sort_values(["group", "ex_dev"], ascending=[True, False]).iterrows():
        name = r.system.split(":", 1)[1].replace("_", r"\_")
        lines.append(f"{name} & {r.group} & {r.ex_dev:.1f} & {r.ex_132:.1f} & {r.match_68:.1f} & {r.reproduced_56} \\\\")
    lines.append(r"\midrule")
    for grp, r in means.iterrows():
        lines.append(f"Mean {grp} & & {r.ex_dev:.1f} & {r.ex_132:.1f} & {r.match_68:.1f} & {r.reproduced_56:.1f} \\\\")
    lines += [r"\bottomrule", r"\end{tabular}"]
    return "\n".join(lines) + "\n"


def tex_table2(rob):
    lines = [r"\begin{tabular}{lrr}", r"\toprule", r"Variant & $n$ & Gap (pts) \\", r"\midrule"]
    for k, v in rob.items():
        if isinstance(v, dict) and "gap" in v:
            lines.append(f"{k.replace('type:', 'error type: ').replace('_', ' ').replace('&', r'\&')} & {v.get('n', v.get('n_systems', ''))} & {v['gap']:+.1f} \\\\")
    lo = rob["leave_one_system_out"]
    lines.append(f"leave one system out & 16 & {lo['min']:+.1f} to {lo['max']:+.1f} \\\\")
    r = rob["regression_control_ex132"]
    lines.append(f"regression, control EX on correct & 16 & {r['coef_bird_specific']:+.1f} (se {r['se']:.1f}) \\\\")
    a = rob["arcwise_labels"]
    lines.append(f"Arcwise labels, erroneous / correct & {a['n_erroneous']}/{a['n_correct']} & {a['gap_erroneous']:+.1f} / {a['gap_correct']:+.1f} \\\\")
    lines += [r"\bottomrule", r"\end{tabular}"]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- main
def flatten(d, p=""):
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            out.update(flatten(v, f"{p}{k}."))
        else:
            out[f"{p}{k}"] = v
    return out


def main():
    D = load()
    df, means, ok, er, c56 = table1(D)
    gaps, M, g = gaps_section(D, ok, er, c56)
    numbers = {
        "n_tasks": {"correct": len(ok), "erroneous": len(er)}, "n_confirmed_errors": len(c56),
        "table1": {"systems": df.set_index("system").to_dict("index"), "group_means": means.to_dict("index")},
        "gaps": gaps, "robustness": table2(D, ok, er, c56, M, g), "revision": revision(D, g),
        "sqlsanity": sqlsanity_section(D, er), "relabel": relabel_section(),
    }
    OUT_DIR.mkdir(exist_ok=True)
    json.dump(numbers, open(OUT_DIR / "paper_numbers.json", "w"), indent=1, default=lambda o: o.item() if hasattr(o, "item") else str(o))
    (OUT_DIR / "table1.tex").write_text(tex_table1(df, means))
    (OUT_DIR / "table2.tex").write_text(tex_table2(numbers["robustness"]))
    flat = flatten(json.loads(json.dumps(numbers, default=lambda o: o.item() if hasattr(o, "item") else str(o))))
    bad, checked = [], 0
    for k, want in PAPER_V4.items():
        got = flat.get(k)
        checked += 1
        if got is None or abs(float(got) - want) > TOL * (0.01 if abs(want) < 1 else 1):
            bad.append((k, want, got))
    print(f"checked {checked} paper numbers, {len(bad)} differ")
    for k, want, got in bad:
        print(f"  DIFFERS  {k}: paper {want}  script {got}")
    print(df.to_string(index=False))
    print(means)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
