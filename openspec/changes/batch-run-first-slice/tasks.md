# Tasks

## 1. Setup

- [ ] 1.1 Add `pyproject.toml` (Python ≥ 3.11, pytest as dev dependency, `pythonpath = ["."]` for pytest), empty `batchrun/__init__.py` and `tests/`; verify `python -m pytest` runs and collects 0 tests without errors
- [ ] 1.2 Add `.gitignore` (`data/`, `__pycache__/`, `.pytest_cache/`, `*.db`); verify `git status` does not show generated files after a test run

## 2. State in SQLite

- [ ] 2.1 Implement `batchrun/db.py`: schema for `runs` and `items` (`next_attempt_at REAL NOT NULL DEFAULT 0`, `attempts NOT NULL DEFAULT 0`), `connect()` with `isolation_level=None` + WAL + `busy_timeout=5000`, and an `immediate(conn)` context manager doing `BEGIN IMMEDIATE`/`COMMIT`/`ROLLBACK`; verify a test that a freshly inserted item has `next_attempt_at = 0` and that `immediate` rolls back on exception
- [ ] 2.2 Implement `store.create_run`: validate (non-empty items, `run_id` matches `^[A-Za-z0-9._-]+$` and not `.`/`..`), then in one `immediate` txn insert the run with `INSERT OR IGNORE` and insert items only when that rowcount == 1; verify with `tests/test_store.py`: new run has N pending items; asking again with a different item list (also after the run is finalized) changes nothing; empty list and `../x` raise and store nothing
- [ ] 2.3 Implement `store.claim_item` (one `immediate` txn: reap expired leases at `attempts >= max_attempts` → `failed` `max_attempts: lease expired`, then UPDATE … RETURNING claim with lease token/expiry, respects `next_attempt_at`, reclaims expired leases); verify tests: claim returns pending item and increments attempts, item with future `next_attempt_at` is not claimed, item with expired lease is claimed again, item whose lease expires `max_attempts` times (max_attempts=3) ends `failed` and is never claimed again
- [ ] 2.4 Implement fenced `store.complete_item` / `store.retry_item` / `store.fail_item` (`WHERE lease_token=? AND status='in_progress'`, clear `lease_token`/`lease_until`, return whether the write applied); verify tests: a stale lease token's result is discarded and the current holder's result is kept; a second write with the same token after completion changes nothing

## 3. Fake API and worker

- [ ] 3.1 Implement `batchrun/fake_api.py` (`TransientError`, `PermanentError`, configurable latency, seeded transient rate, `permanent_ids`, `empty_ids`, `transient_once_ids`, in-flight counter with max seen, requires an idempotency key and records every key it receives); verify `tests/test_fake_api.py` covers each failure type, the counter, and the list of received keys
- [ ] 3.2 Implement `batchrun/worker.py` `process_run` (raise `RunNotFound` for unknown id, return at once if run is not `running`; thread pool of `concurrency` workers, claim → call → record, error rules and exponential backoff from design.md, `stop_event.wait()` instead of sleep, stop when nothing is open, collect every `future.result()`); verify `tests/test_worker.py`: max in-flight ≤ concurrency, transient-then-success ends succeeded with 2 attempts and both calls carry the key `<run_id>:<item_id>`, always-transient ends failed `max_attempts`, permanent fails after 1 attempt, empty output fails `empty_output`, unknown run id raises, finalized run processes nothing
- [ ] 3.3 Add stop/error handling: shared `stop_event`, `KeyboardInterrupt`/SIGTERM sets it and skips finalization, a worker exception sets it and is re-raised; verify tests: setting `stop_event` from another thread makes `process_run` return within ~1 s with the run still `running`; a store function patched to raise makes `process_run` raise and leaves the run `running`
- [ ] 3.4 Add resume test: mark some items succeeded and one item `in_progress` with an expired lease (max_attempts ≥ 2), call `process_run`; verify only open items are processed and the expired one finishes

## 4. Completion and manifest

- [ ] 4.1 Implement `batchrun/completion.py` `finalize_run` (one `immediate` txn: open-item check + counts + failed list + threshold (default 0.005) + conditional `UPDATE runs … WHERE status='running'`; manifest in `<out>/<run_id>/` via unique `NamedTemporaryFile` + fsync + `os.replace`; rewrite missing manifest for an already finalized run); verify `tests/test_completion.py`: 5/1000 failed → `_SUCCESS.json`, 6/1000 → `_FAILED.json`, 4 bad-input + 2 max-attempts failures of 1000 → `_FAILED.json` (every reason counts), processing a `failed` run again claims nothing and leaves `_FAILED.json` unchanged, open items → no manifest, second call writes nothing new, manifest lists failed ids with reasons, two runs with the same `out` get separate directories, no `.tmp` files left behind
- [ ] 4.2 Call `finalize_run` at the end of `process_run`; verify an end-to-end test (`tests/test_e2e.py`) with ~200 items, a few injected failures and a restart in the middle reaches a finalized run with the expected manifest

## 5. One command and docs

- [ ] 5.1 Implement `batchrun/__main__.py` with `demo` subcommand (`--items`, `--concurrency`, `--run-id`, `--db`, `--out`, `--transient-rate`, `--seed`); verify `python -m batchrun demo --items 200` exits 0 and prints status, counts and manifest path (under `data/runs/<run_id>/`), a second call with the same `--run-id` reports the run already finalized (a failed run is reported as failed and not reprocessed), and Ctrl+C during a run exits within a few seconds with code 130
- [ ] 5.2 Write `README.md` (requirements, one command to run the demo, how to run tests, how to see resume by pressing Ctrl+C and re-running); verify the commands in it run as written, including the Ctrl+C → re-run → finalized flow
- [ ] 5.3 Write `DESIGN.md` (one page: parts and run flow, retries and no double recording, how downstream knows and what it gets, detecting wrong-but-not-failing runs, deploy/observe/alert and who gets the alert, what is left out and why, next steps); verify it fits on one page and matches the code
- [ ] 5.4 Create `ai/` with `README.md` (up to five bullets: what was asked, where AI was wrong, what was checked by hand) and copy the OpenSpec change and CLAUDE/agent setup into it; transcripts are exported by the user; verify the folder exists and lists the expected files
