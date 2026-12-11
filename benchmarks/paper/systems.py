"""Every system with recorded SQL predictions for all 1,534 BIRD dev tasks.

SALUS repo (recorded agent SQL):
  frontier:*   GPT-5, GPT-4o, Claude Opus 4.6, Gemini 2.5 Pro, prompted with the pre-2025 questions
  legacy:*     GPT-4o-mini, GPT-4o (old run), Claude 3 Haiku, Claude Haiku 4.5, same questions
  nov:*        the four frontier models re-run on the November 2025 questions
Jin et al. repo (text_to_sql_agents/): their own 16-agent re-evaluation covers 100 tasks only
(results/dev.json), so only upstream full-dev prediction files vendored in that repo are used.
"""
import json
from common import JIN_DIR, load_salus

A = JIN_DIR / "text_to_sql_agents"

JIN_FILES = {
    "jin:TA-SQL": ("tab_json", A / "TA-SQL/results/predict_dev.json"),
    "jin:CodeS-15B+ev": ("tab_json", A / "CodeS/results/predict_dev-codes-15b-bird-with-evidence.json"),
    "jin:CodeS-7B+ev": ("tab_json", A / "CodeS/results/predict_dev-codes-7b-bird-with-evidence.json"),
    "jin:GSR": ("lines", A / "GSR/output/GSR-dev.sql"),
    "jin:RSL-SQL-gpt4o": ("lines", A / "RSL-SQL/main_result/BIRD_DEV/gpt-4o/step4/final_sql.txt"),
    "jin:RSL-SQL-deepseek": ("lines", A / "RSL-SQL/main_result/BIRD_DEV/deepseek/step4/final_sql.txt"),
    "jin:DAIL-SQL-gpt4": ("lines", A / "DAIL-SQL/results/QUESTIONMASK_GPT-4_for_bird.txt"),
    "jin:CSC-SQL-32B": ("lines", A / "csc_sql/data/bird_dev/32b/sampling_think_sql_merge_pred_major_voting_sqls.sql"),
    "jin:CSC-SQL-7B": ("lines", A / "csc_sql/data/bird_dev/7b/sampling_think_sql_merge_pred_major_voting_sqls.sql"),
}


def _read(kind, path):
    if kind == "tab_json":
        d = json.load(open(path))
        return {int(k): v.split("\t----- bird -----\t")[0] for k, v in d.items()}
    lines = [l for l in open(path, encoding="utf-8", errors="replace").read().split("\n") if l.strip()]
    return {i: l.split("\t----- bird -----\t")[0] for i, l in enumerate(lines)}


def load_predictions(salus=None):
    """Returns {system: {task_id: sql}} and the SALUS datasets used."""
    salus = salus or {n: load_salus(n) for n in ("frontier", "legacy", "nov_4agent")}
    preds = {}
    for name, short in (("frontier", "frontier"), ("legacy", "legacy"), ("nov_4agent", "nov")):
        tasks = salus[name]
        for agent in next(iter(tasks.values()))["agents"]:
            preds[f"{short}:{agent}"] = {tid: (t["agents"].get(agent) or {}).get("sql") or "" for tid, t in tasks.items()}
    for system, (kind, path) in JIN_FILES.items():
        p = _read(kind, path)
        assert len(p) == 1534, (system, len(p))
        preds[system] = p
    return preds, salus
