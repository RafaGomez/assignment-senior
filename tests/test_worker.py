import threading
import time

import pytest

from batchrun import store, worker
from batchrun.db import connect
from batchrun.fake_api import FakeApi, TransientError
from batchrun.worker import process_run, RunNotFound

KW = dict(backoff_base=0.001, poll_interval=0.005, max_attempts=3)


def make(db_path, n, run_id="r"):
    c = connect(db_path)
    store.create_run(c, run_id, [(str(i), f"in{i}") for i in range(n)])
    return c


def item(c, i, run_id="r"):
    return c.execute("SELECT * FROM items WHERE run_id=? AND item_id=?", (run_id, str(i))).fetchone()


def test_concurrency_limit_respected(db_path, tmp_path):
    make(db_path, 50)
    api = FakeApi(latency=(0.005, 0.02))
    assert process_run("r", db_path, api, str(tmp_path), concurrency=5, **KW) == "succeeded"
    assert 1 < api.max_in_flight <= 5
    assert len(api.received_keys) == 50


def test_transient_then_success_reuses_key(db_path, tmp_path):
    c = make(db_path, 3)
    api = FakeApi(transient_once_ids={"1"})
    process_run("r", db_path, api, str(tmp_path), concurrency=2, **KW)
    row = item(c, 1)
    assert row["status"] == "succeeded" and row["attempts"] == 2
    assert api.received_keys.count("r:1") == 2


def test_always_transient_fails_max_attempts(db_path, tmp_path):
    c = make(db_path, 3)
    api = FakeApi(always_transient_ids={"1"})
    process_run("r", db_path, api, str(tmp_path), concurrency=2, **KW)
    row = item(c, 1)
    assert row["status"] == "failed" and row["attempts"] == 3
    assert row["error"].startswith("max_attempts: ") and "timeout for 1" in row["error"]


def test_permanent_fails_after_one_attempt(db_path, tmp_path):
    c = make(db_path, 3)
    process_run("r", db_path, FakeApi(permanent_ids={"1"}), str(tmp_path), **KW)
    row = item(c, 1)
    assert row["status"] == "failed" and row["attempts"] == 1 and "bad input" in row["error"]


def test_empty_output_fails(db_path, tmp_path):
    c = make(db_path, 3)
    process_run("r", db_path, FakeApi(empty_ids={"1"}), str(tmp_path), **KW)
    row = item(c, 1)
    assert row["status"] == "failed" and row["error"] == "empty_output"


def test_unknown_run_raises(db_path, tmp_path):
    connect(db_path).close()
    with pytest.raises(RunNotFound):
        process_run("nope", db_path, FakeApi(), str(tmp_path))


def test_finalized_run_processes_nothing(db_path, tmp_path):
    make(db_path, 3)
    process_run("r", db_path, FakeApi(), str(tmp_path), **KW)
    api = FakeApi()
    assert process_run("r", db_path, api, str(tmp_path), **KW) == "succeeded"
    assert api.received_keys == []


# ---- stop / error handling ----
def test_stop_event_returns_promptly_run_stays_running(db_path, tmp_path):
    c = make(db_path, 200)
    api = FakeApi(latency=(0.05, 0.05))
    stop = threading.Event()
    threading.Timer(0.2, stop.set).start()
    t0 = time.time()
    status = process_run("r", db_path, api, str(tmp_path), concurrency=2, stop_event=stop, **KW)
    assert time.time() - t0 < 1.5
    assert status == "running"
    assert store.get_run(c, "r")["status"] == "running"
    assert not list(tmp_path.glob("r/*"))


def test_worker_exception_raises_and_run_stays_running(db_path, tmp_path, monkeypatch):
    c = make(db_path, 10)
    def boom(*a, **k):
        raise RuntimeError("db exploded")
    monkeypatch.setattr(store, "complete_item", boom)
    with pytest.raises(RuntimeError, match="db exploded"):
        process_run("r", db_path, FakeApi(), str(tmp_path), concurrency=3, **KW)
    assert store.get_run(c, "r")["status"] == "running"


def test_keyboard_interrupt_stops_workers(db_path, tmp_path, monkeypatch):
    c = make(db_path, 100)
    api = FakeApi(latency=(0.02, 0.02))
    real_wait = worker.wait
    calls = {"n": 0}
    def fake_wait(fs, timeout=None):
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt
        return real_wait(fs, timeout=timeout)
    monkeypatch.setattr(worker, "wait", fake_wait)
    with pytest.raises(KeyboardInterrupt):
        process_run("r", db_path, api, str(tmp_path), concurrency=2, **KW)
    assert store.get_run(c, "r")["status"] == "running"
    assert not list(tmp_path.glob("r/*"))


# ---- resume ----
def test_resume_processes_only_open_items(db_path, tmp_path):
    c = make(db_path, 10)
    c.execute("UPDATE items SET status='succeeded', output='old', attempts=1 WHERE CAST(item_id AS INT)<6")
    c.execute("UPDATE items SET status='in_progress', lease_token='dead', lease_until=1, "
              "attempts=1 WHERE item_id='6'")
    api = FakeApi()
    assert process_run("r", db_path, api, str(tmp_path), **KW) == "succeeded"
    assert sorted(api.received_keys) == ["r:6", "r:7", "r:8", "r:9"]
    assert item(c, 6)["status"] == "succeeded" and item(c, 6)["attempts"] == 2
    assert item(c, 0)["output"] == "old"
