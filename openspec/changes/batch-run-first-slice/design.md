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
  db.py         # schema + connection helper (WAL, busy_timeout)
  store.py      # create_run, claim_item, complete_item, fail_item, counts
  fake_api.py   # FakeApi: latency, transient/permanent/empty failures, in-flight counter
  worker.py     # process_run(run_id, api, concurrency, ...) -> thread pool loop
  completion.py # finalize_run: threshold + manifest (write tmp, os.replace)
  __main__.py   # argparse: `demo` subcommand
tests/          # one test file per module + end-to-end test
```

**Schema** (two tables):
- `runs(run_id PK, status ['running'|'succeeded'|'failed'], created_at, finished_at, output_dir)`
- `items(run_id, item_id, input, status ['pending'|'in_progress'|'succeeded'|'failed'], attempts, lease_token, lease_until, next_attempt_at, output, error, PK(run_id, item_id))`
- `create_run` uses `INSERT OR IGNORE` for both tables, so asking again for the same run id is a no-op for existing items.

**Claim with a lease** — one atomic statement:
`UPDATE items SET status='in_progress', lease_token=?, lease_until=now+lease, attempts=attempts+1 WHERE rowid = (SELECT rowid FROM items WHERE run_id=? AND ((status='pending' AND next_attempt_at<=now) OR (status='in_progress' AND lease_until<now)) LIMIT 1) RETURNING item_id, input, attempts`.
Needs SQLite ≥ 3.35 (bundled with Python 3.11+). Alternative considered: `BEGIN IMMEDIATE` + SELECT + UPDATE; works too, more code.

**Fenced result writes**: `complete_item`/`fail_item` run `UPDATE ... WHERE run_id=? AND item_id=? AND lease_token=?`. If 0 rows change, the lease was lost and the result is dropped (spec: stale worker). This prevents a double *record*; it cannot prevent a double *external call* after a crash, so processing is at least once and the fake API receives an idempotency key `f"{run_id}:{item_id}"` (documented in DESIGN.md as the requirement on the real API).

**Concurrency**: `ThreadPoolExecutor(max_workers=concurrency)` where each worker loops claim → call API → record until no item is claimable. The pool size *is* the limit, so no extra semaphore. Each thread opens its own SQLite connection (WAL mode, `busy_timeout=5000`). Alternative: asyncio + semaphore — better for 200 concurrent calls in production, but sqlite3 is blocking and threads are enough for the slice.

**Error classes**: `fake_api` raises `TransientError` or `PermanentError`. Worker rules:
- `TransientError` and `attempts < max_attempts` → back to `pending`, `next_attempt_at = now + base * 2**(attempts-1)` (base 0.01 s in tests, a few seconds in demo).
- `TransientError` at max attempts → `failed`, error `max_attempts: <msg>`.
- `PermanentError` → `failed` immediately.
- Empty output → `failed`, error `empty_output`.
- Any other exception → treated as transient (unknown errors should not kill the run).

**When workers stop**: a worker exits when nothing is claimable *and* nothing is `pending` with a future `next_attempt_at` or `in_progress` held by another worker; otherwise it sleeps briefly and polls again. After the pool exits, `finalize_run` is called.

**Finalize once**: `UPDATE runs SET status=?, finished_at=? WHERE run_id=? AND status='running' AND NOT EXISTS (open items)`; write the manifest only if rowcount == 1. Manifest written to `<output_dir>/<name>.tmp` then `os.replace` → atomic for readers. If the process dies between the UPDATE and the write, a re-run sees a finalized run with no manifest and rewrites it (check on startup: finished run + missing manifest → write manifest).

**Fake API**: `FakeApi(latency=(min,max), transient_rate, permanent_ids, empty_ids, seed)`. Deterministic failures via explicit id sets plus a seeded RNG for the transient rate. Keeps an in-flight counter and records the max seen, so the concurrency test can assert it.

**Demo command**: `python -m batchrun demo --items 200 --concurrency 20 --db ./data/batchrun.db --out ./data/runs` — creates a run with a fixed id (or `--run-id`), processes it, finalizes, prints status, counts and manifest path; exit 0 when finalized (whatever the run status), exit 1 on crash. Running it again with the same `--run-id` shows resume.

## Risks / Trade-offs

- [SQLite write contention with many threads] → WAL + busy_timeout; the slice uses ≤ 20 threads; production moves state to Postgres (noted in DESIGN.md).
- [Lease shorter than real processing time (up to 5 min) would cause double processing] → lease is configurable; production default > max item time (e.g. 10 min), with heartbeat left out of the slice.
- [Time-based tests can be flaky] → millisecond latencies, `now` read through a small function, lease-expiry tests set `lease_until` in the past directly instead of sleeping.
- [Stopping mid-item can call the external API twice] → accepted (at least once) + idempotency key; stated in DESIGN.md.
