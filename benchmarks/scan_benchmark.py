"""Run sql-sanity over the gold SQL of a text-to-SQL benchmark (BIRD or Spider layout).

    # BIRD dev:    python benchmarks/scan_benchmark.py dev.json SQL dev_databases > bird_dev.jsonl
    # Spider dev:  python benchmarks/scan_benchmark.py dev.json query database > spider_dev.jsonl

Arguments: the questions JSON, the key holding the gold SQL, and the folder that holds one
<db_id>/<db_id>.sqlite per database. No LLM, no network: sql-sanity parses each gold query and
runs small, time-limited, read-only probes on the SQLite files. One line of JSON per question
with at least one finding.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugins/sql-sanity/skills/sql-sanity/scripts"))
import sqlsanity  # noqa: E402

questions, sql_key, db_dir = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
dbs = {}
for i, q in enumerate(json.loads(questions.read_text())):
    db_id = q["db_id"]
    if db_id not in dbs:
        path = db_dir / db_id / f"{db_id}.sqlite"
        dbs[db_id] = sqlsanity.DB(str(path)) if path.exists() else None
    if dbs[db_id] is None:
        continue
    findings = [f for f in sqlsanity.check_sql(dbs[db_id], q[sql_key]) if f.severity != "INFO"]
    if findings:
        print(json.dumps({"index": i, "db_id": db_id, "question": q["question"], "gold_sql": q[sql_key],
                          "findings": [{"severity": f.severity, "code": f.code, "message": f.message,
                                        "snippet": f.snippet} for f in findings]}, ensure_ascii=False))
