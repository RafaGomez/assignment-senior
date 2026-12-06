# Tasks

## 1. Setup

- [ ] 1.1 Add `pyproject.toml` (Python ≥ 3.11, pytest as dev dependency, `pythonpath = ["."]` for pytest), empty `batchrun/__init__.py` and `tests/`; verify `python -m pytest` runs and collects 0 tests without errors
- [ ] 1.2 Add `.gitignore` (`data/`, `__pycache__/`, `.pytest_cache/`, `*.db`); verify `git status` does not show generated files after a test run

## 2. State in SQLite

- [ ] 2.1 Implement `batchrun/db.py` (schema for `runs` and `items`, connect with WAL + busy_timeout) and `store.create_run` with `INSERT OR IGNORE`; verify with `tests/test_store.py`: new run has N pending items, asking again for the same run id keeps succeeded items unchanged
- [ ] 2.2 Implement `store.claim_item` (atomic UPDATE … RETURNING with lease token/expiry, respects `next_attempt_at`, reclaims expired leases); verify tests: claim returns pending item and increments attempts, item with future `next_attempt_at` is not claimed, item with expired lease is claimed again
- [ ] 2.3 Implement fenced `store.complete_item` / `store.retry_item` / `store.fail_item` (`WHERE lease_token=?`, return whether the write applied); verify test: a stale lease token's result is discarded and the current holder's result is kept

## 3. Fake API and worker

- [ ] 3.1 Implement `batchrun/fake_api.py` (`TransientError`, `PermanentError`, configurable latency, seeded transient rate, `permanent_ids`, `empty_ids`, `transient_once_ids`, in-flight counter with max seen, receives idempotency key); verify `tests/test_fake_api.py` covers each failure type and the counter
- [ ] 3.2 Implement `batchrun/worker.py` `process_run` (thread pool of `concurrency` workers, claim → call → record, error rules and exponential backoff from design.md, stop when nothing is open); verify `tests/test_worker.py`: max in-flight ≤ concurrency, transient-then-success ends succeeded with 2 attempts, always-transient ends failed `max_attempts`, permanent fails after 1 attempt, empty output fails `empty_output`
- [ ] 3.3 Add resume test: mark some items succeeded and one item `in_progress` with an expired lease, call `process_run`; verify only open items are processed and the expired one finishes

## 4. Completion and manifest

- [ ] 4.1 Implement `batchrun/completion.py` `finalize_run` (conditional UPDATE once, threshold default 0.005, manifest via tmp file + `os.replace`, rewrite missing manifest for an already finalized run); verify `tests/test_completion.py`: 5/1000 failed → `_SUCCESS.json`, 6/1000 → `_FAILED.json`, open items → no manifest, second call writes nothing new, manifest lists failed ids with reasons
- [ ] 4.2 Call `finalize_run` at the end of `process_run`; verify an end-to-end test (`tests/test_e2e.py`) with ~200 items, a few injected failures and a restart in the middle reaches a finalized run with the expected manifest

## 5. One command and docs

- [ ] 5.1 Implement `batchrun/__main__.py` with `demo` subcommand (`--items`, `--concurrency`, `--run-id`, `--db`, `--out`, `--transient-rate`, `--seed`); verify `python -m batchrun demo --items 200` exits 0 and prints status, counts and manifest path, and a second call with the same `--run-id` reports the run already finalized
- [ ] 5.2 Write `README.md` (requirements, one command to run the demo, how to run tests, how to see resume by pressing Ctrl+C and re-running); verify the commands in it run as written
- [ ] 5.3 Write `DESIGN.md` (one page: parts and run flow, retries and no double recording, how downstream knows and what it gets, detecting wrong-but-not-failing runs, deploy/observe/alert and who gets the alert, what is left out and why, next steps); verify it fits on one page and matches the code
- [ ] 5.4 Create `ai/` with `README.md` (up to five bullets: what was asked, where AI was wrong, what was checked by hand) and copy the OpenSpec change and CLAUDE/agent setup into it; transcripts are exported by the user; verify the folder exists and lists the expected files
