import pytest

from batchrun import store
from batchrun.store import RunNotFound

ITEMS = [(str(i), f"in{i}") for i in range(10)]


def status_of(conn, item_id, run_id="r"):
    return conn.execute("SELECT * FROM items WHERE run_id=? AND item_id=?",
                        (run_id, item_id)).fetchone()


# ---- create_run ----
def test_new_run_has_pending_items(conn):
    assert store.create_run(conn, "r", ITEMS) is True
    assert store.get_run(conn, "r")["status"] == "running"
    assert store.counts(conn, "r")["pending"] == 10


def test_repeat_request_changes_nothing(conn):
    store.create_run(conn, "r", ITEMS)
    conn.execute("UPDATE items SET status='succeeded', output='o' WHERE item_id='0'")
    assert store.create_run(conn, "r", [("x", "y")] * 1 + [("z", "w")]) is False
    c = store.counts(conn, "r")
    assert c["succeeded"] == 1 and c["pending"] == 9
    assert status_of(conn, "0")["output"] == "o"


def test_repeat_request_after_finalized_changes_nothing(conn):
    store.create_run(conn, "r", ITEMS)
    conn.execute("UPDATE runs SET status='failed'")
    store.create_run(conn, "r", [(str(i), "n") for i in range(250)])
    assert sum(store.counts(conn, "r").values()) == 10
    assert store.get_run(conn, "r")["status"] == "failed"


@pytest.mark.parametrize("run_id,items", [("r", []), ("../x", ITEMS), ("..", ITEMS),
                                          (".", ITEMS), ("a/b", ITEMS), ("", ITEMS)])
def test_invalid_requests_store_nothing(conn, run_id, items):
    with pytest.raises(ValueError):
        store.create_run(conn, run_id, items)
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0


def test_duplicate_item_ids_roll_back_whole_run(conn):
    with pytest.raises(Exception):
        store.create_run(conn, "r", [("1", "a"), ("1", "b")])
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


def test_get_run_unknown(conn):
    with pytest.raises(RunNotFound):
        store.get_run(conn, "nope")


# ---- claim ----
def test_claim_returns_pending_and_counts_attempt(conn):
    store.create_run(conn, "r", [("1", "a")])
    c = store.claim_item(conn, "r", now=100)
    assert c["item_id"] == "1" and c["attempts"] == 1
    row = status_of(conn, "1")
    assert row["status"] == "in_progress" and row["lease_until"] == 100 + store.DEFAULT_LEASE_SECONDS
    assert store.claim_item(conn, "r", now=100) is None  # lease still valid


def test_future_next_attempt_not_claimed(conn):
    store.create_run(conn, "r", [("1", "a")])
    conn.execute("UPDATE items SET next_attempt_at=200")
    assert store.claim_item(conn, "r", now=100) is None
    assert store.claim_item(conn, "r", now=200) is not None


def test_expired_lease_is_claimed_again(conn):
    store.create_run(conn, "r", [("1", "a")])
    store.claim_item(conn, "r", lease_seconds=10, now=100)
    c = store.claim_item(conn, "r", lease_seconds=10, now=111)
    assert c is not None and c["attempts"] == 2


def test_lease_expiring_max_attempts_times_ends_failed(conn):
    store.create_run(conn, "r", [("1", "a")])
    t = 0
    for attempt in range(1, 4):
        c = store.claim_item(conn, "r", max_attempts=3, lease_seconds=10, now=t)
        assert c["attempts"] == attempt
        t += 11
    assert store.claim_item(conn, "r", max_attempts=3, lease_seconds=10, now=t) is None
    row = status_of(conn, "1")
    assert row["status"] == "failed" and row["error"] == "max_attempts: lease expired"
    assert store.claim_item(conn, "r", max_attempts=3, now=t + 1000) is None


# ---- fenced writes ----
def test_stale_token_result_discarded(conn):
    store.create_run(conn, "r", [("1", "a")])
    first = store.claim_item(conn, "r", lease_seconds=10, now=0)
    second = store.claim_item(conn, "r", lease_seconds=10, now=20)
    assert store.complete_item(conn, "r", "1", first["lease_token"], "stale") is False
    assert store.complete_item(conn, "r", "1", second["lease_token"], "good") is True
    row = status_of(conn, "1")
    assert row["status"] == "succeeded" and row["output"] == "good"


def test_second_write_with_same_token_changes_nothing(conn):
    store.create_run(conn, "r", [("1", "a")])
    c = store.claim_item(conn, "r", now=0)
    assert store.complete_item(conn, "r", "1", c["lease_token"], "good") is True
    assert store.fail_item(conn, "r", "1", c["lease_token"], "late") is False
    assert store.retry_item(conn, "r", "1", c["lease_token"], "late", 5) is False
    row = status_of(conn, "1")
    assert row["status"] == "succeeded" and row["output"] == "good" and row["lease_token"] is None


def test_retry_and_fail_record_state(conn):
    store.create_run(conn, "r", [("1", "a"), ("2", "b")])
    a = store.claim_item(conn, "r", now=0)
    assert store.retry_item(conn, "r", a["item_id"], a["lease_token"], "boom", 50)
    row = status_of(conn, a["item_id"])
    assert row["status"] == "pending" and row["next_attempt_at"] == 50 and row["error"] == "boom"
    b = store.claim_item(conn, "r", now=0)
    assert store.fail_item(conn, "r", b["item_id"], b["lease_token"], "bad")
    assert status_of(conn, b["item_id"])["status"] == "failed"
