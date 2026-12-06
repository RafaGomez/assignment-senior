import pytest

from batchrun import db


def test_new_item_defaults(conn):
    conn.execute("INSERT INTO runs (run_id, created_at) VALUES ('r', 0)")
    conn.execute("INSERT INTO items (run_id, item_id, input) VALUES ('r', '1', 'x')")
    row = conn.execute("SELECT next_attempt_at, attempts, status FROM items").fetchone()
    assert row["next_attempt_at"] == 0
    assert row["attempts"] == 0
    assert row["status"] == "pending"


def test_immediate_commits(conn):
    with db.immediate(conn):
        conn.execute("INSERT INTO runs (run_id, created_at) VALUES ('r', 0)")
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1


def test_immediate_rolls_back_on_exception(conn):
    with pytest.raises(RuntimeError):
        with db.immediate(conn):
            conn.execute("INSERT INTO runs (run_id, created_at) VALUES ('r', 0)")
            raise RuntimeError("boom")
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    assert not conn.in_transaction
