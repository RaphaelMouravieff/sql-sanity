"""Priority 1 steps 1 and 4: which BIRD version is which, which databases, and task 1280.

    python benchmarks/paper/versions_check.py    # writes results/versions_check.json
"""
import collections
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import NEW_DB_DIR, OLD_DB_DIR, OLD_DEV, OUT_DIR, SALUS_DIR, db_path, load_salus, run_sql  # noqa: E402


def same(tasks, ref, key="SQL"):
    return {"gold_sql_identical": sum(t["gold_sql"].strip() == ref[i][key].strip() for i, t in tasks.items()),
            "question_identical": sum(t["question"] == ref[i]["question"] for i, t in tasks.items())}


def table_digest(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.text_factory = lambda b: b.decode(errors="replace")
    out = {}
    for (t,) in con.execute("select name from sqlite_master where type='table'"):
        rows = sorted(map(repr, con.execute(f'select * from "{t}"')))
        out[t] = (len(rows), hashlib.md5("\n".join(rows).encode()).hexdigest())
    return out


def main():
    res = {}
    off = json.load(open(OLD_DEV))
    sq = json.load(open(SALUS_DIR / "data/query/sqld_dev.json"))
    nov_ref = {x["question_id"]: x for x in json.load(open(SALUS_DIR / "data/query/BIRD_1106_dev.json"))}
    fr, nv = load_salus("frontier"), load_salus("nov_4agent")
    res["frontier_vs"] = {"official_dev_zip_20240627": same(fr, off), "SALUS_sqld_dev": same(fr, sq),
                          "BIRD_1106_dev": same(fr, nov_ref)}
    res["nov_4agent_vs"] = {"official_dev_zip_20240627": same(nv, off), "SALUS_sqld_dev": same(nv, sq),
                            "BIRD_1106_dev": same(nv, nov_ref)}
    diff = [i for i in range(1534) if off[i]["SQL"] != sq[i]["SQL"] or off[i]["question"] != sq[i]["question"]]
    res["frontier_vs_official_tasks_differing"] = diff
    res["on_those_tasks_nov_equals"] = {"official": sum(nov_ref[i]["SQL"] == off[i]["SQL"] for i in diff),
                                        "frontier": sum(nov_ref[i]["SQL"] == sq[i]["SQL"] for i in diff)}
    # databases: official dev.zip vs Mini-Dev package
    dbs = {}
    for p in sorted(Path(OLD_DB_DIR).glob("*/*.sqlite")):
        a, b = table_digest(p), table_digest(Path(NEW_DB_DIR) / p.parent.name / p.name)
        dbs[p.parent.name] = {t: {"rows_official": a[t][0], "rows_minidev": b.get(t, (None,))[0]}
                              for t in a if a[t] != b.get(t)}
    res["db_tables_differing_official_vs_minidev"] = dbs
    # which databases reproduce the gold results recorded by SALUS for the November run
    stat = collections.Counter()
    for tid, t in nv.items():
        if not dbs.get(t["db_id"]):
            continue
        rec = set(map(tuple, t["gold_result"]["rows"] or []))
        o = run_sql(db_path(OLD_DB_DIR, t["db_id"]), t["gold_sql"])[0]
        m = run_sql(db_path(NEW_DB_DIR, t["db_id"]), t["gold_sql"])[0]
        stat[f"official={o is not None and set(o) == rec}, minidev={m is not None and set(m) == rec}"] += 1
    res["nov_recorded_gold_reproduced_on_tasks_of_changed_dbs"] = dict(stat)
    # task 1280
    t = nv[1280]
    fix = ("SELECT COUNT(DISTINCT T1.ID) FROM Patient AS T1 INNER JOIN Laboratory AS T2 ON T1.ID = T2.ID "
           "WHERE T2.GOT < 60 AND T1.SEX = 'M'")
    res["task_1280"] = {"question": t["question"], "nov_gold_sql": t["gold_sql"],
                        "nov_gold_same_as_old": t["gold_sql"] == fr[1280]["gold_sql"],
                        "recorded_by_SALUS": t["gold_result"]["rows"],
                        "nov_gold_on_official_dbs": run_sql(db_path(OLD_DB_DIR, "thrombosis_prediction"), t["gold_sql"])[0],
                        "nov_gold_on_minidev_dbs": run_sql(db_path(NEW_DB_DIR, "thrombosis_prediction"), t["gold_sql"])[0],
                        "distinct_patients_official": run_sql(db_path(OLD_DB_DIR, "thrombosis_prediction"), fix)[0],
                        "distinct_patients_minidev": run_sql(db_path(NEW_DB_DIR, "thrombosis_prediction"), fix)[0]}
    OUT_DIR.mkdir(exist_ok=True)
    json.dump(res, open(OUT_DIR / "versions_check.json", "w"), indent=1, default=list)
    print(json.dumps({k: v for k, v in res.items() if k != "frontier_vs_official_tasks_differing"}, indent=1, default=list))


if __name__ == "__main__":
    main()
