"""Finish a run once: apply the failure threshold and write the manifest."""
import json
import os
import tempfile

from .db import immediate, now as _now
from .store import get_run, counts, validate_run_id

DEFAULT_THRESHOLD = 0.005
MANIFEST_NAMES = {"succeeded": "_SUCCESS.json", "failed": "_FAILED.json"}


def manifest_path(out_dir, run_id, status):
    return os.path.join(out_dir, run_id, MANIFEST_NAMES[status])


def _write_atomic(path, payload):
    """Unique temp file in the same directory, fsync, then os.replace."""
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile("w", dir=directory, suffix=".tmp",
                                      delete=False, encoding="utf-8")
    try:
        with tmp:
            json.dump(payload, tmp, indent=2, sort_keys=True)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    except BaseException:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
        raise


def finalize_run(conn, run_id, out_dir, threshold=DEFAULT_THRESHOLD, now=None):
    """Finalize a finished run exactly once and write its manifest.

    Returns None while items are still open. Otherwise returns a summary dict
    (status, counts, manifest_path, finalized_now). For an already finalized run
    nothing changes, except a missing manifest is rewritten from the database.
    """
    validate_run_id(run_id)
    ts = _now() if now is None else now
    finalized_now = False
    with immediate(conn):
        run = get_run(conn, run_id)
        c = counts(conn, run_id)
        total = sum(c.values())
        if run["status"] == "running":
            if c["pending"] or c["in_progress"]:
                return None
            ratio = c["failed"] / total  # total >= 1: empty runs are rejected
            status = "succeeded" if ratio <= threshold + 1e-12 else "failed"
            cur = conn.execute(
                "UPDATE runs SET status=?, finished_at=?, output_dir=? "
                "WHERE run_id=? AND status='running'", (status, ts, out_dir, run_id))
            finalized_now = cur.rowcount == 1
            finished_at = ts
        else:
            status = run["status"]
            finished_at = run["finished_at"]
        failed_items = [
            {"item_id": r["item_id"], "reason": r["error"], "attempts": r["attempts"]}
            for r in conn.execute(
                "SELECT item_id, error, attempts FROM items "
                "WHERE run_id=? AND status='failed' ORDER BY item_id", (run_id,))
        ]
    path = manifest_path(out_dir, run_id, status)
    if finalized_now or not os.path.exists(path):
        _write_atomic(path, {
            "run_id": run_id,
            "status": status,
            "total": total,
            "succeeded": c["succeeded"],
            "failed": c["failed"],
            "failure_ratio": c["failed"] / total,
            "threshold": threshold,
            "finished_at": finished_at,
            "failed_items": failed_items,
        })
    return {"status": status, "total": total, "succeeded": c["succeeded"],
            "failed": c["failed"], "manifest_path": path, "finalized_now": finalized_now}
