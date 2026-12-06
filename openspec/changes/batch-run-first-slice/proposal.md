# Proposal

## Why

Every month a batch of ~60,000 independent items is processed by hand: a person launches the run, watches it and retries failures. We need the thinnest end-to-end slice that does this on its own: it takes a run request, processes the items without going over the API's limit on calls at the same time, survives being stopped, retries what is worth retrying, and tells the downstream step when the run is finished. It must run on a laptop with one command (take-home assignment, 2-hour budget).

## What Changes

- New Python package `batchrun` that keeps run and item state in a single SQLite file.
- A run is requested with a run id and a list of items. Requesting the same run id again resumes the run instead of creating a new one.
- A fixed pool of workers claims items with a time-limited lease, calls a **fake external API** (a stub that sleeps and sometimes fails), and records the result. The pool size is the limit on calls at the same time (production value 200, small default for the demo).
- Temporary failures are retried with backoff up to a max number of attempts. Permanent failures (bad input) are not retried. A "success" with empty output counts as a failure (a quality check).
- If processing stops in the middle of an item, the lease expires and another worker (or a restarted process) picks the item up again. A stale worker cannot overwrite a newer result.
- When no item is left pending, the run is finalized once: if failed items are ≤ 0.5% (every failure counts, bad input included), a `_SUCCESS.json` manifest (counts + list of failed items with reasons) is written for the downstream step; otherwise a `_FAILED.json` manifest is written and the downstream step must not start.
- A failed run is final: nothing relaunches it automatically. Trying again is a person's decision, made by requesting a new run id.
- Every API call carries the idempotency key `<run id>:<item id>`, which the real API supports, so a call repeated after a crash or retry has no extra effect.
- One command (`python -m batchrun demo`) runs a run end to end and prints the result. pytest tests cover each behavior.
- Deliverables from the assignment: `README.md` (how to run), `DESIGN.md` (one page, the full production design), `ai/` folder.

## Capabilities

### New Capabilities
- `batch-run-processing`: requesting or resuming a run, processing its items with a limit on calls at the same time, leases, retry rules, and the empty-output check.
- `run-completion`: deciding when a run is finished, applying the 0.5% failure threshold, and the manifest the downstream step reads.

### Modified Capabilities
<!-- none: greenfield repository -->

## Impact

- New code: `batchrun/` package, `tests/`, `pyproject.toml`, `README.md`, `DESIGN.md`, `ai/`.
- Dependencies: Python 3.11+ standard library (`sqlite3`, `threading`, `json`, `argparse`); `pytest` for tests only. No external services.
- Out of scope for this slice (recorded in DESIGN.md): real API client, distributed workers / queue, scheduler, metrics backend and alerting, a web API, multi-tenant reuse by other teams.
