# batchrun

First slice of an automated monthly batch run: takes a run request (run id + items), processes the
items against a **fake** external API with a limit on concurrent calls, retries temporary failures,
survives being stopped, and writes a manifest (`_SUCCESS.json` / `_FAILED.json`) for the downstream
step. State lives in one SQLite file. See `DESIGN.md` for the design.

## Requirements

Python 3.11+ (standard library only). `pytest` for the tests.

## Run the demo (one command)

```
python -m batchrun demo --items 200
```

Prints the run status, counts and the manifest path (`data/runs/<run-id>/_SUCCESS.json`).
Options: `--concurrency` (default 20), `--run-id` (default `demo`), `--db`, `--out`,
`--transient-rate`, `--seed`, `--backoff`, `--bad-items`.

- Running it again with the same `--run-id` does not reprocess: a finished run is only reported
  (a `failed` run stays failed).
- `--bad-items` injects bad-input and empty-output items, so the run ends above the 0.5% limit and
  writes `_FAILED.json`:
  `python -m batchrun demo --items 200 --run-id bad --bad-items`
- To start over, use a new `--run-id` (or delete `data/`).

Exit codes: `0` when the run is finalized (also when it ends `failed`: read the printed status or the
manifest), `1` on an error (the run is not finalized), `130` on Ctrl+C.

The manifest holds `run_id`, `status`, `total`, `succeeded`, `failed`, `failure_ratio`, `threshold`
(0.005), `finished_at` and `failed_items` (`item_id`, `reason`, `attempts` for each failed item).

## See resume (Ctrl+C, then run again)

```
python -m batchrun demo --items 3000 --run-id resume-demo
# press Ctrl+C after a second or two: exits with code 130, run stays 'running', no manifest
python -m batchrun demo --items 3000 --run-id resume-demo
# only the open items are processed; the run is finalized and the manifest path is printed
```

## Scenarios to try

Each command uses its own `--run-id`, so they can run one after another against the same
`data/` folder. Expected outcome is on the right. Start from a clean state by deleting `data/`.
The fake API runs on threads, so counts in the "flaky" scenarios can change a little between runs.

| # | Scenario | Command | Expected |
|---|---|---|---|
| 1 | Happy path | `python -m batchrun demo --items 200 --run-id happy` | `succeeded`, 200/0, `_SUCCESS.json` |
| 2 | Run again (idempotent) | `python -m batchrun demo --items 200 --run-id happy` | `already exists`, `not reprocessed`, same counts |
| 3 | Bigger run, high concurrency | `python -m batchrun demo --items 5000 --concurrency 50 --run-id big` | `succeeded`, 5000/0 |
| 4 | No parallelism | `python -m batchrun demo --items 300 --concurrency 1 --backoff 0.05 --run-id serial` | `succeeded`, slower |
| 5 | Retries recover transient errors | `python -m batchrun demo --items 1000 --transient-rate 0.3 --backoff 0.02 --run-id flaky-ok` | usually `succeeded` with 0–5 failed (≤ 0.5%) |
| 6 | Retries exhausted, over the limit | `python -m batchrun demo --items 500 --transient-rate 0.5 --backoff 0.05 --run-id flaky-bad` | `failed`, ~15 failed (`max_attempts`), `_FAILED.json` |
| 7 | Bad input and empty output | `python -m batchrun demo --items 200 --bad-items --run-id bad` | `failed`, 194/6 (3%), `_FAILED.json` |
| 8 | A failed run is final | `python -m batchrun demo --items 200 --run-id bad` | `run already finalized as 'failed'`, no reprocessing |
| 9 | API completely down | `python -m batchrun demo --items 50 --transient-rate 1.0 --backoff 0.01 --run-id down` | `failed`, 0/50, every item has 5 attempts |
| 10 | Missing manifest is rewritten | delete `data/runs/happy/_SUCCESS.json`, then repeat command 1 | file is back, nothing reprocessed |
| 11 | Invalid run id | `python -m batchrun demo --items 10 --run-id ../escape` | `error: invalid run_id`, exit code `1` |
| 12 | Empty run | `python -m batchrun demo --items 0 --run-id empty` | `error: a run needs at least one item`, exit code `1` |
| 13 | Stop and resume | see "See resume" above | exit `130`, then only open items are processed |

"194/6" means `succeeded=194 failed=6`. `--backoff 0.0x` only shortens the wait between retries so
the flaky scenarios finish fast. With 5 attempts at a 50% error rate, about 3% of items fail every
attempt, which is above the 0.5% limit.

Show the exit code after a command: `echo $?` (bash) or `$LASTEXITCODE` (PowerShell).

Read a manifest (summary, then the first failed items):

```
python -c "import json,sys; d=json.load(open(sys.argv[1])); f=d.pop('failed_items'); print(d); print(f[:5])" data/runs/bad/_FAILED.json
```

Look at the item state in SQLite (status and attempts per run):

```
python -c "import sqlite3; c=sqlite3.connect('data/batchrun.db'); [print(r) for r in c.execute('SELECT run_id, status, COUNT(*), MAX(attempts) FROM items GROUP BY run_id, status ORDER BY run_id')]"
```

Scenarios that the CLI cannot set up (a crash between the database commit and the manifest, a worker
slower than its lease, two processes on the same run id) are covered by `tests/test_e2e.py`:

```
python -m pytest tests/test_e2e.py -v                    # all end-to-end scenarios
python -m pytest tests/test_e2e.py -v -k "parallel"      # two executions / two processes, same run id
python -m pytest tests/test_e2e.py -v -k "lease"         # lease expiry, late result discarded
python -m pytest tests/test_e2e.py -v -k "crash or restart"  # crash and restart, then finalize
python -m pytest tests/test_e2e.py -v -k "threshold"     # 0.5% limit boundaries
```

## Tests

```
pip install pytest
python -m pytest
```

## Where to look next

- `DESIGN.md`: the design on one page (leases, idempotency keys, the 0.5% threshold, production plan).
- `openspec/changes/batch-run-first-slice/`: proposal, decisions, specs written as scenarios, tasks.
- `ai/README.md`: how AI was used, what went wrong, what is still unchecked.
- `batchrun/`: `__main__.py` (CLI), `db.py` (schema, write lock), `store.py` (runs, leases, results),
  `worker.py` (thread pool, Ctrl+C), `fake_api.py`, `completion.py` (finalize, manifest).
  `tests/` mirrors these modules and adds `test_e2e.py`.
