# Data versions (downloaded 2026-12-11)

All inputs are fetched by `fetch_data.sh`; `SHA256SUMS` holds the hash of every file used.

| Input | Source | Version / commit | SHA-256 |
|:--|:--|:--|:--|
| BIRD dev (official, the one sql-sanity scanned) | https://bird-bench.oss-cn-beijing.aliyuncs.com/dev.zip | folder `dev_20240627`, `dev.json` dated 2024-06-27, databases 2024-06-14 | dev.zip `cdd6d19f…a630`, dev.json `630272f2…2f06` |
| SALUS | https://github.com/ucisharadlab/SALUS | `f92b31eb3ebec436dc080923d2b4558f68a61e10` (2026-10-15) | see SHA256SUMS |
| Jin et al. (Arcwise-Plat-SQL, agent outputs) | https://github.com/uiuc-kang-lab/text_to_sql_benchmarks | `fe766045c55b6875a43b30e9ac7683df5582f8cf` (2026-08-27) | see SHA256SUMS |
| BIRD Mini-Dev (official evaluation script; databases for a sensitivity check) | https://github.com/bird-bench/mini_dev + Drive package `13VLWIwpw5E3d5DUkMvzw7hvHE67a4XkG` (minidev_0703) | `1c49a375e76c471e218564da3f4617513d33e371` | package `aeb211c0…f2be` |

Execution accuracy follows the official rule (`mini_dev/evaluation/evaluation_ex.py`, `calculate_ex`):
`set(predicted rows) == set(gold rows)`, 30 s time-out, error or time-out = 0. Python 3.13, SQLite 3 from the
standard library, sqlglot 30.40.0 for sql-sanity (the BIRD dev gold scan still gives 73 HIGH findings with it).

## Which version is which (`versions_check.py` → `results/versions_check.json`)

* **SALUS "frontier" and "legacy" gold** (`bird_dev_frontier.json.gz`, `bird_dev_legacy.json.gz`) are identical,
  task by task, to SALUS's `data/query/sqld_dev.json`, which is also the "original SQL" column of SQLDriller's
  released outputs. They are **not** identical to the official dev.zip served today: 70 of 1,534 tasks differ
  (44 gold SQL, 30 questions). The official `dev.json` (2024-06-27) is the one sql-sanity scanned; SALUS ships it
  too, as `data/query/dev.json` (same hash). We could not obtain an older official file to date `sqld_dev.json`
  exactly (the BIRD news page announces cleaned dev sets on 2023-09-25 and 2025-11-13; we did not find a note for June 2024).
* **SALUS "nov_4agent" gold** is identical to `BIRD_1106_dev.json` (the November 2025 revision, `bird_sql_dev_20251106`)
  on all 1,534 tasks. 1,060 gold SQL and 1,325 questions are unchanged from the frontier version.
* **Databases.** The November 2025 revision publishes no new databases. The "complete package" its dataset card
  links to is the Mini-Dev package (minidev_0703), whose SQLite files are trimmed for 3 databases (formula_1,
  toxicology, thrombosis_prediction: e.g. 106 instead of 806 rows in `Examination`) and differ in row content in
  2 more. The gold results SALUS recorded for the November run are reproduced by the official full databases
  (693 of 700 tasks on the 5 changed databases) and not by the Mini-Dev ones (83 fail). So "new databases" =
  the official dev databases; every accuracy here uses them. huggingface.co is blocked from this environment, so
  the November questions were taken from SALUS's copy.
* **89 replaced questions**: `difflib.SequenceMatcher(None, old_question, nov_question).ratio() < 0.5` gives exactly 89
  tasks (list in `results/replaced_questions_89.csv`). pilot/v3.py was not available here; this rule reproduces its count.
* **88 Mini-Dev rewordings** (Pilot B): Arcwise-Plat-SQL question ≠ frontier question for exactly 88 of its 498 tasks.
