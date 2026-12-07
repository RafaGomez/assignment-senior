# AGENTS.md

Take-home assignment: `batchrun`, a first slice of a monthly batch run (claim items → call a fake API
with bounded concurrency → retry → finalize → write `_SUCCESS.json` / `_FAILED.json`). Python 3.11+,
standard library only, state in one SQLite file.

## Read first (in this order)

1. `README.md` – how to run the demo, resume, and tests.
2. `DESIGN.md` – the design in one page (leases, idempotency keys, 0.5% failure threshold, production plan).
3. `openspec/changes/batch-run-first-slice/` – proposal, `design.md` (decisions), `specs/*/spec.md`
   (requirements as scenarios), `tasks.md` (what was built). Specs are the source of truth for behavior.
4. `ai/README.md` – what went wrong during implementation (SQLite lock contention, Ctrl+C testing) and
   what is still unchecked.

The original brief is `doc/Senior Engineer II, Data Platform - Take-home-assignment-v2.pdf`.

## Code map (`batchrun/`, ~500 lines)

| File | Role |
|---|---|
| `__main__.py` | CLI (`python -m batchrun demo ...`) |
| `db.py` | Schema, connection setup, process-wide write lock (`write_tx`) |
| `store.py` | Request run, claim items with lease, record results (lease-token checked) |
| `worker.py` | Thread pool: claim → call → record; SIGINT handling |
| `fake_api.py` | Fake external API (latency, transient errors, idempotency key) |
| `completion.py` | Finalize once, apply threshold, write manifest atomically |

Tests mirror modules: `tests/test_<module>.py`, plus `tests/test_e2e.py`.

## Commands

```
python -m pytest                          # all tests
python -m batchrun demo --items 200       # end-to-end demo; output in data/ (gitignored)
```

## Skip / duplicates (don't read twice)

- `ai/openspec/` = copy of `openspec/changes/`.
- `ai/agent-setup/` = copy of `.claude/commands/` and `.agents/workflows/`.
- `3 - implementation with claude sonnet.txt` (root) = copy of the one in `ai/`.
- `ai/*.txt`, `ai/*.jsonl` – long session transcripts; read only for history.
- `.claude/`, `.agents/` – OpenSpec tooling (skills/commands), not project code.
- `doc/Batch Run Design Review.html` – presentation of the design; `DESIGN.md` has the same content.

## Conventions

- Changes go through OpenSpec: propose → apply → verify → archive (`/opsx:*` commands). Keep
  `DESIGN.md`, the change's `design.md`, and code consistent when behavior changes.
- No third-party runtime dependencies; `pytest` is the only dev dependency.
- Branches: work on `master`, PR target is `main`.
