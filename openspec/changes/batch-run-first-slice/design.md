# Design

## Context

Greenfield repo. See proposal.md for motivation and specs/ for required behavior. Constraints: Python + SQLite + pytest, runs on a laptop with one command, about 2 hours of work. The item processing is a black box, replaced by a fake API. This file is the plan for the code slice; the one-page `DESIGN.md` at the repo root describes the full production design (deploy, metrics, alerts, what is left out).

## Goals / Non-Goals

**Goals:**
- A single process that takes a run from "requested" to "manifest written", and can be killed and restarted at any time.
- State in SQLite so recovery is "start again with the same run id".
- Tests that run in seconds (fake API latency in milliseconds, failures injected deterministically).

**Non-Goals:**
- Several processes / machines sharing work (the lease design allows it later, not tested now).
- Async I/O, a message queue, a web API, a scheduler, real metrics or alerting.
- Packaging, Docker, CI.

## Decisions

**Layout** (flat, small modules):
```
batchrun/
  db.py         # schema + connect (autocommit, WAL, busy_timeout) + immediate() txn helper
  store.py      # create_run, claim_item (reap + claim), complete/retry/fail_item, counts
  fake_api.py   # FakeApi: latency, transient/permanent/empty failures, in-flight counter
  worker.py     # process_run(run_id, api, concurrency, ...) -> thread pool loop
  completion.py # finalize_run: threshold + manifest (write tmp, os.replace)
  __main__.py   # argparse: `demo` subcommand
tests/          # one test file per module + end-to-end test
```

**Schema** (two tables):
- `runs(run_id PK, status ['running'|'succeeded'|'failed'], created_at, finished_at, output_dir)`
- `items(run_id, item_id, input, status ['pending'|'in_progress'|'succeeded'|'failed'], attempts INTEGER NOT NULL DEFAULT 0, lease_token, lease_until REAL, next_attempt_at REAL NOT NULL DEFAULT 0, output, error, PK(run_id, item_id))`. All times are UNIX epoch seconds (REAL). `next_attempt_at` is never NULL, otherwise `next_attempt_at <= now` would be NULL and new items could never be claimed.

**Connections and transactions** (a process-wide `threading.Lock` also wraps every write transaction: with 50 threads SQLite's unfair busy handler let some threads starve past `busy_timeout` and the run died with `database is locked`; the lock queues our own threads, `busy_timeout` still covers other processes): every connection is opened with `isolation_level=None` (autocommit), WAL, `busy_timeout=5000`. Every write that spans more than one statement runs in an explicit `BEGIN IMMEDIATE … COMMIT` (ROLLBACK on error) through one small helper. Why: Python's default opens DEFERRED transactions; a read that then upgrades to a write can get `database is locked` right away without waiting for `busy_timeout`. `BEGIN IMMEDIATE` takes the write lock up front, so the busy timeout applies.

**Run request** (`create_run`): validate first (non-empty items; `run_id` matches `^[A-Za-z0-9._-]+$` and is not `.`/`..`, so it is safe as a directory name). Then, in one `BEGIN IMMEDIATE`: `INSERT OR IGNORE INTO runs …`; insert items **only if that insert's rowcount == 1** (the run is new). A repeated request never touches items, and a crash mid-insert rolls back, so a half-populated run cannot exist. `process_run` raises `RunNotFound` for an unknown id and returns right away if `runs.status != 'running'`.

**Claim with a lease** — one `BEGIN IMMEDIATE` transaction, two statements:
1. Reap expired leases that used all attempts: `UPDATE items SET status='failed', error='max_attempts: lease expired', lease_token=NULL, lease_until=NULL WHERE run_id=? AND status='in_progress' AND lease_until<now AND attempts>=max_attempts`.
2. Claim: `UPDATE items SET status='in_progress', lease_token=?, lease_until=now+lease, attempts=attempts+1 WHERE rowid = (SELECT rowid FROM items WHERE run_id=? AND ((status='pending' AND next_attempt_at<=now) OR (status='in_progress' AND lease_until<now)) LIMIT 1) RETURNING item_id, input, attempts`.

Every claim counts as an attempt, including a reclaim after an expired lease, so an item that crashes its worker or is slower than the lease cannot loop forever. Step 1 matters: only adding `attempts<max_attempts` to the claim would leave such an item `in_progress` forever and the run would never finish. `RETURNING` needs SQLite ≥ 3.35 (bundled with Python 3.11+).

**Fenced result writes**: `complete_item`/`retry_item`/`fail_item` run `UPDATE ... SET …, lease_token=NULL, lease_until=NULL WHERE run_id=? AND item_id=? AND lease_token=? AND status='in_progress'`. If 0 rows change, the lease was lost and the result is dropped (spec: stale worker). Clearing the lease fields and checking the status means a terminal item can never be overwritten. This prevents a double *record*. A double *call* can still happen (crash after the call, expired lease, retry), so every call passes the idempotency key `f"{run_id}:{item_id}"`, the same on every attempt. The real API supports idempotency keys, so a repeated call is not applied twice: calls are at least once, effects are once. The fake API records every key it receives so tests can check that retries and reclaims reuse the key.

**Concurrency**: `ThreadPoolExecutor(max_workers=concurrency)` where each worker loops claim → call API → record until no item is claimable. The pool size *is* the limit, so no extra semaphore. Each thread opens its own SQLite connection (settings above). Alternative: asyncio + semaphore — better for 200 concurrent calls in production, but sqlite3 is blocking and threads are enough for the slice.

**Error classes**: `fake_api` raises `TransientError` or `PermanentError`. Worker rules:
- `TransientError` and `attempts < max_attempts` → back to `pending`, `next_attempt_at = now + base * 2**(attempts-1)` (base 0.01 s in tests, a few seconds in demo).
- `TransientError` at max attempts → `failed`, error `max_attempts: <msg>`.
- `PermanentError` → `failed` immediately.
- Empty output → `failed`, error `empty_output`.
- Any other exception → treated as transient (unknown errors should not kill the run).

**When workers stop**: a worker exits when nothing is claimable *and* nothing is `pending` with a future `next_attempt_at` or `in_progress` held by another worker; otherwise it waits briefly and polls again. Every wait is `stop_event.wait(delay)` (a shared `threading.Event`), never `time.sleep`, and the loop checks `stop_event` before each claim.

**Interrupt and errors**: Ctrl+C only reaches the main thread, and `with ThreadPoolExecutor` waits for every worker on exit, so a plain Ctrl+C would hang until the whole run is done. Instead, `process_run` submits the workers, then waits on the futures in a `try/except KeyboardInterrupt`; on interrupt (or SIGTERM, whose handler sets the same event) it sets `stop_event`, waits for in-flight items (fake API calls are short; a lost item is recovered by its lease), skips `finalize_run`, and exits non-zero. It calls `future.result()` on every future, so a worker exception (e.g. a database error that `busy_timeout` did not absorb) sets `stop_event`, is raised to the caller and the run is not finalized. Errors from the API call are handled by the error rules above; only errors from claim/record are allowed to stop the process. `finalize_run` runs only after all workers exited normally.

**Finalize once**: one `BEGIN IMMEDIATE` transaction does it all: check no item is open, count total/succeeded/failed and collect failed items, decide the status from the threshold (`failed` counts every failed item, whatever its reason: bad input, empty output, max attempts, lease expired; no reason is excluded), `UPDATE runs SET status=?, finished_at=? WHERE run_id=? AND status='running'`. Because the counts and the update see the same snapshot under the write lock, an item finishing in between cannot be missed. Write the manifest only if rowcount == 1 (`total` is always ≥ 1 because empty runs are rejected, so the ratio cannot divide by zero).

**Manifest file**: written to `<out>/<run_id>/` (one directory per run, created with `exist_ok=True`; `run_id` is already validated). Write to a unique temp file in that directory (`tempfile.NamedTemporaryFile(dir=…, suffix=".tmp", delete=False)`), `flush` + `os.fsync`, close, then `os.replace` to `_SUCCESS.json` / `_FAILED.json`. Unique names mean two writers never share a temp file; the last `os.replace` wins with identical content. If the process dies between the UPDATE and the write, a re-run sees a finalized run with no manifest and rewrites it from the DB (check on start: finished run + missing manifest → write manifest).

**A failed run is final**: nothing relaunches it. `process_run` already returns at once for a run that is not `running`, and `create_run` ignores a repeated run id, so asking again for a failed run changes nothing. There is no auto-retry loop, scheduler hook or reset command in the slice. Trying again is a person's decision: they request a new run id (e.g. `2026-12-retry1`), which leaves the failed run and its `_FAILED.json` as the record. Why: a run above 0.5% usually means something systemic (bad input feed, API outage) that a blind relaunch would repeat.

**Fake API**: `FakeApi(latency=(min,max), transient_rate, permanent_ids, empty_ids, seed)`. Deterministic failures via explicit id sets plus a seeded RNG for the transient rate. Keeps an in-flight counter and records the max seen, so the concurrency test can assert it.

**Demo command**: `python -m batchrun demo --items 200 --concurrency 20 --db ./data/batchrun.db --out ./data/runs` (manifest lands in `./data/runs/<run_id>/`) — creates a run with a fixed id (or `--run-id`), processes it, finalizes, prints status, counts and manifest path; exit 0 when finalized (whatever the run status), exit 130 on Ctrl+C, exit 1 on error. Running it again with the same `--run-id` resumes a `running` run; for a finalized run it only prints the stored status and manifest path (a `failed` run is reported as failed, not reprocessed).

## Risks / Trade-offs

- [SQLite write contention with many threads] → WAL + busy_timeout; the slice uses ≤ 20 threads; production moves state to Postgres (noted in DESIGN.md).
- [Lease shorter than real processing time (up to 5 min) would cause double processing, and each expiry uses an attempt] → lease is configurable; production default > max item time (e.g. 10 min), with heartbeat left out of the slice. Expired leases are bounded by `max_attempts`, so the worst case is a failed item, not a stuck run.
- [Waiting for in-flight items on Ctrl+C could take up to 5 min with the real API] → fine for the fake API; in production the process exits after a grace period and leases recover the items.
- [Time-based tests can be flaky] → millisecond latencies, `now` read through a small function, lease-expiry tests set `lease_until` in the past directly instead of sleeping.
- [Stopping mid-item can call the external API twice] → the real API supports idempotency keys and every attempt sends the same key, so the second call has no extra effect.
- [Bad input counts toward 0.5%, so a bad upstream feed fails the run] → intended: the run is not handed downstream, `_FAILED.json` lists the bad items with reasons, and a person decides what to do.
- [No automatic relaunch means a person must act on every failed run] → intended; the alert on a failed run (DESIGN.md) is what brings that person in.
