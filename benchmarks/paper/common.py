"""Shared helpers for the paper experiments (no network, no LLM, no API).

Paths are taken from environment variables so every script can be rerun elsewhere:
  SALUS_DIR   clone of github.com/ucisharadlab/SALUS
  JIN_DIR     clone of github.com/uiuc-kang-lab/text_to_sql_benchmarks
  OLD_DB_DIR  dev_databases/ of the official BIRD dev.zip (dev_20240627)
  NEW_DB_DIR  databases used for the November 2025 revision (see VERSIONS.md)
  OLD_DEV     dev.json of the official BIRD dev.zip
"""
import ast
import gzip
import json
import os
import sqlite3
import time
from pathlib import Path

SALUS_DIR = Path(os.environ.get("SALUS_DIR", "/home/user/dl/SALUS"))
JIN_DIR = Path(os.environ.get("JIN_DIR", "/home/user/dl/text_to_sql_benchmarks"))
OLD_DB_DIR = Path(os.environ.get("OLD_DB_DIR", "/home/user/dl/bird/dev_20240627/dev_databases"))
NEW_DB_DIR = Path(os.environ.get("NEW_DB_DIR", "/home/user/dl/nov/minidev/MINIDEV/dev_databases"))
OLD_DEV = Path(os.environ.get("OLD_DEV", "/home/user/dl/bird/dev_20240627/dev.json"))
OUT_DIR = Path(__file__).resolve().parent / "results"
MAX_ROWS = int(os.environ.get("EX_MAX_ROWS", "2000000"))  # guard against cartesian blow-ups
TIMEOUT = float(os.environ.get("EX_TIMEOUT", "30"))  # same 30 s meta time-out as the official script


def _lit(x):
    if isinstance(x, str):
        try:
            return json.loads(x)
        except Exception:
            return ast.literal_eval(x)
    return x


def load_salus(name):
    """name in {frontier, legacy, nov_4agent}. Returns {task_id(int): task} with agents decoded."""
    data = json.load(gzip.open(SALUS_DIR / f"src/data/processed_query/bird_dev_{name}.json.gz"))
    out = {}
    for t in data:
        t = dict(t)
        agents = _lit(t["agents"])
        t["agents"] = {k: _lit(v) for k, v in agents.items()}
        t["gold_result"] = _lit(t["gold_result"])
        out[int(t["task_id"])] = t
    return out


def db_path(root, db_id):
    return str(Path(root) / db_id / f"{db_id}.sqlite")


def run_sql(path, sql, timeout=TIMEOUT):
    """Execute read-only with a wall-clock limit. Returns (rows | None, error | None)."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.text_factory = lambda b: b.decode(errors="replace")
    deadline = time.monotonic() + timeout
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
    try:
        cur = conn.execute(sql)
        rows = []
        while True:
            chunk = cur.fetchmany(10000)
            if not chunk:
                break
            rows.extend(chunk)
            if len(rows) > MAX_ROWS:
                return None, "too_large"
        return rows, None
    except sqlite3.OperationalError as e:
        return None, "timeout" if "interrupted" in str(e) else f"error: {e}"
    except MemoryError:
        return None, "too_large"
    except Exception as e:  # noqa: BLE001
        return None, f"error: {e}"
    finally:
        conn.close()


def ex_match(pred_rows, gold_rows):
    """Official BIRD execution accuracy: set(predicted) == set(gold) (evaluation_ex.py, calculate_ex)."""
    if pred_rows is None or gold_rows is None:
        return 0
    return int(set(pred_rows) == set(gold_rows))
