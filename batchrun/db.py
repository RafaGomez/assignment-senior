"""SQLite schema, connection setup and an explicit write-transaction helper."""
import sqlite3
import threading
import time
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id      TEXT PRIMARY KEY,
    status      TEXT NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'succeeded', 'failed')),
    created_at  REAL NOT NULL,
    finished_at REAL,
    output_dir  TEXT
);
CREATE TABLE IF NOT EXISTS items (
    run_id          TEXT NOT NULL,
    item_id         TEXT NOT NULL,
    input           TEXT,
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'in_progress', 'succeeded', 'failed')),
    attempts        INTEGER NOT NULL DEFAULT 0,
    lease_token     TEXT,
    lease_until     REAL,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    output          TEXT,
    error           TEXT,
    PRIMARY KEY (run_id, item_id)
);
CREATE INDEX IF NOT EXISTS items_open ON items (run_id, status);
"""


# SQLite's busy handler polls with backoff and is not fair: with dozens of threads in one
# process some starve past busy_timeout. A process-wide lock queues our own threads;
# busy_timeout still covers other processes.
_WRITE_LOCK = threading.Lock()


def now() -> float:
    """Current time as UNIX epoch seconds. One place to read the clock."""
    return time.time()


def connect(path: str) -> sqlite3.Connection:
    """Open a connection: autocommit (we manage transactions), WAL, busy timeout.

    Every thread must open its own connection.
    """
    conn = sqlite3.connect(path, isolation_level=None, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript(SCHEMA)
    return conn


@contextmanager
def immediate(conn: sqlite3.Connection):
    """BEGIN IMMEDIATE ... COMMIT, ROLLBACK on error.

    IMMEDIATE takes the write lock up front, so busy_timeout applies instead of
    an instant 'database is locked' on a read-to-write upgrade.
    """
    with _WRITE_LOCK:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")
