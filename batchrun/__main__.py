"""CLI: `python -m batchrun demo`."""
import argparse
import os
import sys

from . import store
from .completion import MANIFEST_NAMES, manifest_path
from .db import connect
from .fake_api import FakeApi
from .worker import process_run


def demo(args) -> int:
    os.makedirs(os.path.dirname(os.path.abspath(args.db)), exist_ok=True)
    conn = connect(args.db)
    items = [(f"item-{i:05d}", f"payload-{i}") for i in range(args.items)]
    created = store.create_run(conn, args.run_id, items, output_dir=args.out)
    print(f"run {args.run_id}: {'created' if created else 'already exists'}")

    # every 50th item has bad input, every 70th returns nothing (only visible on bigger runs)
    api = FakeApi(latency=(0.005, 0.03), transient_rate=args.transient_rate, seed=args.seed,
                  permanent_ids={items[i][0] for i in range(49, len(items), 50)} if args.bad_items else (),
                  empty_ids={items[i][0] for i in range(69, len(items), 70)} if args.bad_items else ())
    previous = store.get_run(conn, args.run_id)["status"]
    try:
        status = process_run(args.run_id, args.db, api, args.out, concurrency=args.concurrency,
                             backoff_base=args.backoff, poll_interval=0.05)
    except KeyboardInterrupt:
        print("interrupted: run is still 'running'; run the same command again to resume",
              file=sys.stderr)
        return 130
    except Exception as e:  # visible error, run not finalized
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1

    c = store.counts(conn, args.run_id)
    if previous != "running":
        print(f"run already finalized as '{status}' (not reprocessed)")
    print(f"status: {status}")
    print(f"counts: succeeded={c['succeeded']} failed={c['failed']} "
          f"pending={c['pending']} in_progress={c['in_progress']}")
    if status in MANIFEST_NAMES:
        print(f"manifest: {manifest_path(args.out, args.run_id, status)}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="batchrun")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("demo", help="process a demo run with a fake API")
    d.add_argument("--items", type=int, default=200)
    d.add_argument("--concurrency", type=int, default=20)
    d.add_argument("--run-id", default="demo")
    d.add_argument("--db", default="./data/batchrun.db")
    d.add_argument("--out", default="./data/runs")
    d.add_argument("--transient-rate", type=float, default=0.1)
    d.add_argument("--seed", type=int, default=1)
    d.add_argument("--backoff", type=float, default=0.5, help="retry backoff base, seconds")
    d.add_argument("--bad-items", action="store_true",
                   help="inject bad-input and empty-output items (makes the run fail the 0.5%% check)")
    args = p.parse_args(argv)
    try:
        return demo(args)
    except (ValueError, store.RunNotFound) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
