"""Run every trap: execute the plausible query and the correct one, and check
that sqlsanity flags the plausible one (and stays quiet on the correct one).

    python traps/run_traps.py            # table in the terminal
    python traps/run_traps.py --json     # machine-readable
"""

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "plugins/sql-sanity/skills/sql-sanity/scripts"))
import sqlsanity  # noqa: E402

DB_PATH = ROOT / "traps" / "shop.db"
TRAPS = json.loads((ROOT / "traps" / "traps.json").read_text())


def answer(con, sql):
    row = con.execute(sql).fetchone()
    return row[0] if row else None


def main() -> int:
    con = sqlite3.connect(DB_PATH)
    db = sqlsanity.DB(str(DB_PATH))
    results = []
    for t in TRAPS:
        naive_codes = [f.code for f in sqlsanity.check_sql(db, t["naive_sql"]) if f.severity != "INFO"]
        correct_codes = [f.code for f in sqlsanity.check_sql(db, t["correct_sql"]) if f.severity != "INFO"]
        results.append({
            "id": t["id"], "question": t["question"],
            "plausible_answer": answer(con, t["naive_sql"]),
            "correct_answer": answer(con, t["correct_sql"]),
            "caught": all(c in naive_codes for c in t["expected"]),
            "naive_findings": naive_codes, "false_alarms_on_correct": correct_codes,
        })
    if "--json" in sys.argv:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    else:
        for r in results:
            mark = "caught" if r["caught"] else "MISSED"
            print(f"{r['id']:<20} plausible={r['plausible_answer']!s:<12} correct={r['correct_answer']!s:<12} "
                  f"{mark}  {','.join(r['naive_findings'])}"
                  + (f"  FALSE ALARM: {r['false_alarms_on_correct']}" if r["false_alarms_on_correct"] else ""))
        caught = sum(r["caught"] for r in results)
        print(f"\n{caught}/{len(results)} traps caught, "
              f"{sum(bool(r['false_alarms_on_correct']) for r in results)} false alarms on the correct queries")
    ok = all(r["caught"] and not r["false_alarms_on_correct"] for r in results)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
