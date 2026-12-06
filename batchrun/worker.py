"""Thread pool that processes a run: claim -> call API -> record."""
import signal
import threading
from concurrent.futures import ThreadPoolExecutor, wait

from . import store
from .completion import DEFAULT_THRESHOLD, finalize_run
from .db import connect, now as _now
from .fake_api import PermanentError
from .store import RunNotFound  # noqa: F401  (re-exported)


def _record(conn, run_id, item, outcome_fn, cfg):
    """Call the API for a claimed item and write the result (fenced by lease token)."""
    item_id, token, attempts = item["item_id"], item["lease_token"], item["attempts"]
    key = f"{run_id}:{item_id}"
    try:
        output = outcome_fn(item_id, item["input"], key)
    except PermanentError as e:
        store.fail_item(conn, run_id, item_id, token, f"permanent: {e}")
    except Exception as e:  # transient, or unknown (should not kill the run)
        if attempts >= cfg["max_attempts"]:
            store.fail_item(conn, run_id, item_id, token, f"max_attempts: {e}")
        else:
            delay = cfg["backoff_base"] * 2 ** (attempts - 1)
            store.retry_item(conn, run_id, item_id, token, str(e), _now() + delay)
    else:
        if output is None or not str(output).strip():
            store.fail_item(conn, run_id, item_id, token, "empty_output")
        else:
            store.complete_item(conn, run_id, item_id, token, output)


def _worker(db_path, run_id, api, cfg, stop):
    conn = connect(db_path)
    try:
        while not stop.is_set():
            item = store.claim_item(conn, run_id, cfg["max_attempts"], cfg["lease_seconds"])
            if item is None:
                c = store.counts(conn, run_id)
                if not c["pending"] and not c["in_progress"]:
                    return  # nothing open: done
                stop.wait(cfg["poll_interval"])  # waiting for backoff or another lease
                continue
            _record(conn, run_id, item, api.call, cfg)
    except BaseException:
        stop.set()
        raise
    finally:
        conn.close()


def process_run(run_id, db_path, api, out_dir, concurrency=5, max_attempts=5,
                lease_seconds=store.DEFAULT_LEASE_SECONDS, backoff_base=1.0,
                poll_interval=0.05, threshold=DEFAULT_THRESHOLD, stop_event=None):
    """Process every open item of a run, then finalize it.

    Returns the run status. Returns 'running' without finalizing if `stop_event`
    was set. Raises RunNotFound, a worker's exception, or KeyboardInterrupt
    (after stopping the workers); in those cases the run is not finalized.
    """
    stop = stop_event or threading.Event()
    conn = connect(db_path)
    try:
        run = store.get_run(conn, run_id)
        if run["status"] != "running":
            finalize_run(conn, run_id, out_dir, threshold)  # only rewrites a missing manifest
            return run["status"]

        cfg = dict(max_attempts=max_attempts, lease_seconds=lease_seconds,
                   backoff_base=backoff_base, poll_interval=poll_interval)
        old_sigterm = None
        if threading.current_thread() is threading.main_thread():
            old_sigterm = signal.signal(signal.SIGTERM, lambda *_: stop.set())
        pool = ThreadPoolExecutor(max_workers=concurrency)
        futures = [pool.submit(_worker, db_path, run_id, api, cfg, stop)
                   for _ in range(concurrency)]
        try:
            try:
                while True:
                    done, not_done = wait(futures, timeout=0.2)
                    if not not_done:
                        break
            except KeyboardInterrupt:
                stop.set()
                raise
            finally:
                pool.shutdown(wait=True)  # in-flight items finish; leases cover the rest
                if old_sigterm is not None:
                    signal.signal(signal.SIGTERM, old_sigterm)
            for f in futures:
                f.result()  # re-raise any worker exception
        except BaseException:
            stop.set()
            raise
        if stop.is_set():
            return "running"
        result = finalize_run(conn, run_id, out_dir, threshold)
        return result["status"] if result else "running"
    finally:
        conn.close()
