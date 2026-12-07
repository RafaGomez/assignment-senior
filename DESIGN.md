# Design: monthly batch run (~60,000 items)

**Parts and flow.** A *run request* (run id + items) is stored in a database (SQLite in the slice,
Postgres in production). A *worker pool* of N workers claims items, calls the external API, records the
result (N = the API's limit on calls at the same time, 200 in production). When no item is open, *finalize*
decides the run status once and writes the manifest. Flow: request → claim → call → record → finalize → manifest.
Triggered by the monthly scheduler; the same command with the same run id is also the restart.

**Retries and no double recording.** Temporary errors go back to `pending` with exponential backoff, up to
`max_attempts`; bad input and empty output fail at once. Items are held by a *lease*; if a worker dies, the lease
expires and the item is claimed again (every claim counts as an attempt, so a poison item ends `failed`, never stuck).
Results are written only with the current lease token, so a slow old worker cannot overwrite a newer result. A call can
still be made twice (crash after the call), so every call carries the key `<run id>:<item id>`, which the API supports:
calls are at-least-once, effects are once. A repeated run request is ignored, so a restart never duplicates items.

**How downstream knows, and what it gets.** One directory per run: `<root>/<run id>/_SUCCESS.json` or `_FAILED.json`
(written atomically). The downstream step starts only when `_SUCCESS.json` exists. The manifest has run id, status,
totals, failure ratio, threshold and every failed item with its reason. Status is `succeeded` when failed items are
≤ 0.5% of the run, counting *every* failure reason. A failed run is final: nothing relaunches it. A person asks for a
new run id after looking at `_FAILED.json`.

**Wrong but not failing.** "Success" is not proof of good output. In the slice: empty output counts as a failure.
In production add: output checks per item (schema, ranges), run-level checks against last month (item count, success
rate, average output size, distribution of key fields; a drop or jump of a set size holds the run), a small sample
reviewed by a person, and a check that the item count matches the source before starting.

**Deploy, observe, alert.** One container image of the worker, run by the scheduler as a job (not a service), with
state in a managed Postgres and manifests in object storage. Metrics: items by status, attempts, calls in flight,
error rate by type, API latency, time to finish, run age. Alerts: run failed (`_FAILED.json`), run not finished by an
expected time, no progress for 15 min, error rate spike. Alerts go to the on-call of the team that owns this pipeline
(who that is must be agreed; I assumed one exists), with the run id and manifest link.

**Left out of the slice, and why.** Real API client (black box here). Several workers on several machines (the
lease design allows it; not tested). Heartbeat to extend leases (the lease just has to be longer than the slowest
item, 5 min, so use ~10 min). Postgres, scheduler, metrics and alerting (production work, no value in a laptop slice).
asyncio (threads are enough at 20; 200 calls at once is better with asyncio or a pool of processes). Per-item rate
limiting and a circuit breaker if the API is down (today it would burn attempts). Authentication, multi-tenant reuse
by other teams (needs per-team run ids, quotas and output roots).

**Next steps.**
* Once the use cases are validated, migrate the DB to Postgres and remove SQLite.
* Containerize the workers with Docker to run them in Kubernetes pods.
* Handle the 200 request limit so it works properly across multiple pods. Add jitter to retries.
* Mock the external API using the same error codes as the real one, and handle specific scenarios based on those codes (429 Too Many Requests, Retry-After, etc)
* Improve observability: add OpenTelemetry, structured logs, and useful metrics.
* Implement a quality gate for items to catch silent bad runs (e.g. item schema validation, required fields, minimum size, etc)

