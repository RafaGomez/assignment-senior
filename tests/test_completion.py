import json
import os

import pytest

from batchrun import store
from batchrun.completion import finalize_run
from batchrun.db import connect
from batchrun.fake_api import FakeApi
from batchrun.worker import process_run


def make(conn, n, failed=(), run_id="r", reasons=None):
    store.create_run(conn, run_id, [(str(i), "x") for i in range(n)])
    conn.execute("UPDATE items SET status='succeeded', output='o' WHERE run_id=?", (run_id,))
    for k, i in enumerate(failed):
        reason = (reasons or {}).get(i, "bad input")
        conn.execute("UPDATE items SET status='failed', error=? WHERE run_id=? AND item_id=?",
                     (reason, run_id, str(i)))


def files(out, run_id="r"):
    d = os.path.join(out, run_id)
    return sorted(os.listdir(d)) if os.path.isdir(d) else []


def test_within_threshold_success(conn, tmp_path):
    make(conn, 1000, failed=range(5))
    res = finalize_run(conn, "r", str(tmp_path))
    assert res["status"] == "succeeded" and files(tmp_path) == ["_SUCCESS.json"]
    m = json.load(open(res["manifest_path"]))
    assert m["total"] == 1000 and m["failed"] == 5 and m["succeeded"] == 995
    assert [f["item_id"] for f in m["failed_items"]] == sorted(str(i) for i in range(5))
    assert m["failed_items"][0]["reason"] == "bad input" and m["threshold"] == 0.005


def test_above_threshold_failed(conn, tmp_path):
    make(conn, 1000, failed=range(6))
    assert finalize_run(conn, "r", str(tmp_path))["status"] == "failed"
    assert files(tmp_path) == ["_FAILED.json"]


def test_every_reason_counts(conn, tmp_path):
    reasons = {0: "permanent: bad", 1: "permanent: bad", 2: "empty_output", 3: "permanent: bad",
               4: "max_attempts: timeout", 5: "max_attempts: lease expired"}
    make(conn, 1000, failed=range(6), reasons=reasons)
    res = finalize_run(conn, "r", str(tmp_path))
    assert res["status"] == "failed" and files(tmp_path) == ["_FAILED.json"]


def test_open_items_no_manifest(conn, tmp_path):
    make(conn, 10)
    conn.execute("UPDATE items SET status='pending' WHERE item_id='3'")
    assert finalize_run(conn, "r", str(tmp_path)) is None
    assert store.get_run(conn, "r")["status"] == "running" and files(tmp_path) == []
    conn.execute("UPDATE items SET status='in_progress' WHERE item_id='3'")
    assert finalize_run(conn, "r", str(tmp_path)) is None


def test_second_call_changes_nothing(conn, tmp_path):
    make(conn, 10)
    first = finalize_run(conn, "r", str(tmp_path))
    mtime = os.stat(first["manifest_path"]).st_mtime_ns
    second = finalize_run(conn, "r", str(tmp_path))
    assert first["finalized_now"] and not second["finalized_now"]
    assert os.stat(first["manifest_path"]).st_mtime_ns == mtime
    assert files(tmp_path) == ["_SUCCESS.json"]


def test_missing_manifest_is_rewritten(conn, tmp_path):
    make(conn, 10, failed=[0])
    first = finalize_run(conn, "r", str(tmp_path))
    before = json.load(open(first["manifest_path"]))
    os.remove(first["manifest_path"])  # crash between UPDATE and write
    again = finalize_run(conn, "r", str(tmp_path))
    assert not again["finalized_now"]
    assert json.load(open(again["manifest_path"])) == before


def test_two_runs_share_out_root(conn, tmp_path):
    make(conn, 10, run_id="a")
    make(conn, 10, failed=range(5), run_id="b")
    finalize_run(conn, "a", str(tmp_path)); finalize_run(conn, "b", str(tmp_path))
    assert files(tmp_path, "a") == ["_SUCCESS.json"] and files(tmp_path, "b") == ["_FAILED.json"]


def test_no_tmp_files_left(conn, tmp_path):
    make(conn, 10)
    finalize_run(conn, "r", str(tmp_path))
    assert not [f for f in files(tmp_path) if f.endswith(".tmp")]


def test_failed_run_is_final(db_path, tmp_path):
    c = connect(db_path)
    store.create_run(c, "r", [(str(i), "x") for i in range(10)])
    api = FakeApi(permanent_ids={"1", "2"})
    kw = dict(backoff_base=0.001, poll_interval=0.005)
    assert process_run("r", db_path, api, str(tmp_path), **kw) == "failed"
    path = os.path.join(tmp_path, "r", "_FAILED.json")
    before, mtime = open(path).read(), os.stat(path).st_mtime_ns
    api2 = FakeApi()
    assert process_run("r", db_path, api2, str(tmp_path), **kw) == "failed"
    assert api2.received_keys == []
    assert open(path).read() == before and os.stat(path).st_mtime_ns == mtime
    assert files(tmp_path) == ["_FAILED.json"]
