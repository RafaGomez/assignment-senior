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

## See resume (Ctrl+C, then run again)

```
python -m batchrun demo --items 3000 --run-id resume-demo
# press Ctrl+C after a second or two: exits with code 130, run stays 'running', no manifest
python -m batchrun demo --items 3000 --run-id resume-demo
# only the open items are processed; the run is finalized and the manifest path is printed
```

## Tests

```
pip install pytest
python -m pytest
```
