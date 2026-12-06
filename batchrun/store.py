"""Run and item state: request a run, claim items with a lease, record results."""
import re
import sqlite3
import uuid

from .db import immediate, now as _now

RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")

DEFAULT_LEASE_SECONDS = 600.0
DEFAULT_MAX_ATTEMPTS = 5


class RunNotFound(Exception):
    pass


def validate_run_id(run_id: str) -> None:
    if not isinstance(run_id, str) or not RUN_ID_RE.match(run_id) or run_id in (".", ".."):
        raise ValueError(f"invalid run_id: {run_id!r}")


def create_run(conn, run_id, items, output_dir=None, now=None) -> bool:
    """Store a run and all its items as pending, all or nothing.

    `items` is a list of (item_id, input) pairs. A run id that already exists is
    ignored entirely. Returns True if the run was created.
    """
    validate_run_id(run_id)
    items = list(items)
    if not items:
        raise ValueError("a run needs at least one item")
    ts = _now() if now is None else now
    with immediate(conn):
        cur = conn.execute(
            "INSERT OR IGNORE INTO runs (run_id, status, created_at, output_dir) "
            "VALUES (?, 'running', ?, ?)",
            (run_id, ts, output_dir),
        )
        if cur.rowcount != 1:
            return False
        conn.executemany(
            "INSERT INTO items (run_id, item_id, input) VALUES (?, ?, ?)",
            [(run_id, str(i), inp) for i, inp in items],
        )
    return True


def get_run(conn, run_id):
    row = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
    if row is None:
        raise RunNotFound(run_id)
    return row


def claim_item(conn, run_id, max_attempts=DEFAULT_MAX_ATTEMPTS,
               lease_seconds=DEFAULT_LEASE_SECONDS, now=None):
    """Reap exhausted expired leases, then claim one item. Returns a Row or None.

    Every claim counts as an attempt, including a reclaim after an expired lease.
    """
    ts = _now() if now is None else now
    token = uuid.uuid4().hex
    with immediate(conn):
        conn.execute(
            "UPDATE items SET status='failed', error='max_attempts: lease expired', "
            "lease_token=NULL, lease_until=NULL "
            "WHERE run_id=? AND status='in_progress' AND lease_until<? AND attempts>=?",
            (run_id, ts, max_attempts),
        )
        row = conn.execute(
            "UPDATE items SET status='in_progress', lease_token=?, lease_until=?, "
            "attempts=attempts+1 "
            "WHERE rowid = (SELECT rowid FROM items WHERE run_id=? AND "
            "((status='pending' AND next_attempt_at<=?) OR "
            " (status='in_progress' AND lease_until<?)) LIMIT 1) "
            "RETURNING item_id, input, attempts, lease_token",
            (token, ts + lease_seconds, run_id, ts, ts),
        ).fetchone()
    return row


def _fenced(conn, run_id, item_id, token, set_sql, params) -> bool:
    with immediate(conn):
        cur = conn.execute(
            f"UPDATE items SET {set_sql}, lease_token=NULL, lease_until=NULL "
            "WHERE run_id=? AND item_id=? AND lease_token=? AND status='in_progress'",
            (*params, run_id, item_id, token),
        )
    return cur.rowcount == 1


def complete_item(conn, run_id, item_id, token, output) -> bool:
    return _fenced(conn, run_id, item_id, token,
                   "status='succeeded', output=?, error=NULL", (output,))


def retry_item(conn, run_id, item_id, token, error, next_attempt_at) -> bool:
    return _fenced(conn, run_id, item_id, token,
                   "status='pending', error=?, next_attempt_at=?", (error, next_attempt_at))


def fail_item(conn, run_id, item_id, token, error) -> bool:
    return _fenced(conn, run_id, item_id, token, "status='failed', error=?", (error,))


def counts(conn, run_id) -> dict:
    rows = conn.execute(
        "SELECT status, COUNT(*) AS n FROM items WHERE run_id=? GROUP BY status", (run_id,)
    ).fetchall()
    out = {"pending": 0, "in_progress": 0, "succeeded": 0, "failed": 0}
    out.update({r["status"]: r["n"] for r in rows})
    return out

