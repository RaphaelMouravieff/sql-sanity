"""Run sql-sanity over the gold SQL of the BIRD dev set (1,534 questions).

    # 1. download and unzip BIRD dev from https://bird-bench.github.io (dev.zip, then dev_databases.zip)
    # 2. run:
    python bird/scan_bird.py /path/to/dev_20240627 > bird/scan.jsonl

No LLM, no network: sql-sanity parses each gold query and runs small read-only probes
on the SQLite databases (about 75 s on a laptop).
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugins/sql-sanity/skills/sql-sanity/scripts"))
import sqlsanity  # noqa: E402

base = Path(sys.argv[1])
dbs = {}
for q in json.loads((base / "dev.json").read_text()):
    db_id = q["db_id"]
    if db_id not in dbs:
        dbs[db_id] = sqlsanity.DB(str(base / "dev_databases" / db_id / f"{db_id}.sqlite"))
    findings = sqlsanity.check_sql(dbs[db_id], q["SQL"])
    print(json.dumps({"question_id": q["question_id"], "db_id": db_id,
                      "findings": [{"severity": f.severity, "code": f.code, "message": f.message,
                                    "snippet": f.snippet} for f in findings]}, ensure_ascii=False))
