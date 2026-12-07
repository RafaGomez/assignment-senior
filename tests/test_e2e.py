"""End-to-end tests: request a run, process it with the fake API, check DB + manifest.

Each test drives the real `process_run` (thread pool, SQLite, leases, finalization)
or the CLI, and only fakes the external API.
"""
import json
import os
import subprocess
import sys
import threading
import time
from collections import Counter

import pytest

from batchrun import completion, store
from batchrun.__main__ import main
from batchrun.db import connect
from batchrun.fake_api import FakeApi
from batchrun.worker import process_run

KW = dict(concurrency=8, backoff_base=0.001, poll_interval=0.005, max_attempts=3)
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Crash(BaseException):
    """Stands in for the process dying (kill -9, OOM): not caught as an item error."""


class ScriptedApi:
    """Wraps FakeApi with per-item behaviour the fake API does not offer.

    slow:  item_id -> (seconds, "once" | "always"): sleep, then return a 'late' result.
    crash: item ids whose call raises Crash, i.e. takes the whole process down.
    """

    def __init__(self, inner=None, slow=None, crash=()):
        self.inner = inner or FakeApi()
        self.slow = slow or {}
        self.crash = set(crash)
        self.calls = Counter()
        self.keys = []
        self._lock = threading.Lock()

    def call(self, item_id, payload, idempotency_key):
        with self._lock:
            self.calls[item_id] += 1
            n = self.calls[item_id]
            self.keys.append(idempotency_key)
        if item_id in self.crash:
            raise Crash(f"poison item {item_id}")
        if item_id in self.slow:
            seconds, mode = self.slow[item_id]
            if mode == "always" or n == 1:
                time.sleep(seconds)
                return f"late:{payload}:{n}"
        return self.inner.call(item_id, payload, idempotency_key)


def new_run(db_path, run_id, n):
    conn = connect(db_path)
    assert store.create_run(conn, run_id, [(str(i), f"in{i}") for i in range(n)])
    return conn


def items_by_id(conn, run_id):
    return {r["item_id"]: r for r in
            conn.execute("SELECT * FROM items WHERE run_id=?", (run_id,))}


def run_dir(out, run_id):
    return os.path.join(out, run_id)


def load(out, run_id, name):
    with open(os.path.join(out, run_id, name), encoding="utf-8") as f:
        return json.load(f)


def snapshot(conn, run_id):
    run = dict(store.get_run(conn, run_id))
    items = {k: dict(v) for k, v in items_by_id(conn, run_id).items()}
    return run, items


# --------------------------------------------------------------------------- restart


def test_restart_in_the_middle_reaches_finalized_run(db_path, tmp_path):
    c = connect(db_path)
    store.create_run(c, "e2e", [(str(i), f"in{i}") for i in range(200)])
    kwargs = dict(latency=(0.002, 0.01), transient_rate=0.05, seed=7,
                  permanent_ids={"10"}, empty_ids={"20"}, always_transient_ids={"30"})

    stop = threading.Event()
    api1 = FakeApi(**kwargs)
    threading.Timer(0.15, stop.set).start()
    assert process_run("e2e", db_path, api1, str(tmp_path), stop_event=stop, **KW) == "running"
    mid = store.counts(c, "e2e")
    assert 0 < mid["succeeded"] < 200
    assert not os.path.exists(os.path.join(tmp_path, "e2e"))

    api2 = FakeApi(**kwargs)
    assert process_run("e2e", db_path, api2, str(tmp_path), **KW) == "failed"  # 3/200 > 0.5%
    called = {k.split(":")[1] for k in api2.received_keys}
    assert len(called) <= 200 - mid["succeeded"] + 8  # only open items (plus any abandoned in flight)

    m = json.load(open(os.path.join(tmp_path, "e2e", "_FAILED.json")))
    assert m["total"] == 200 and m["failed"] == 3
    assert {f["item_id"]: f["reason"].split(":")[0] for f in m["failed_items"]} == {
        "10": "permanent", "20": "empty_output", "30": "max_attempts"}
    assert store.counts(c, "e2e")["pending"] == 0


# --------------------------------------------------------------------------- happy path


def test_happy_path_every_item_succeeds_once(db_path, tmp_path):
    out = str(tmp_path / "out")
    conn = new_run(db_path, "happy", 100)
    api = FakeApi(latency=(0.001, 0.004), seed=3)

    assert process_run("happy", db_path, api, out, **KW) == "succeeded"

    # every item called exactly once, with key <run>:<item>
    assert sorted(api.received_keys) == sorted(f"happy:{i}" for i in range(100))
    assert api.max_in_flight <= KW["concurrency"]
    items = items_by_id(conn, "happy")
    assert all(r["status"] == "succeeded" for r in items.values())
    assert all(r["attempts"] == 1 for r in items.values())
    assert all(r["output"] == f"result:in{k}" for k, r in items.items())
    assert all(r["lease_token"] is None for r in items.values())

    run = store.get_run(conn, "happy")
    assert run["status"] == "succeeded" and run["finished_at"] is not None
    assert sorted(os.listdir(run_dir(out, "happy"))) == ["_SUCCESS.json"]
    m = load(out, "happy", "_SUCCESS.json")
    assert m == {"run_id": "happy", "status": "succeeded", "total": 100, "succeeded": 100,
                 "failed": 0, "failure_ratio": 0.0, "threshold": completion.DEFAULT_THRESHOLD,
                 "finished_at": run["finished_at"], "failed_items": []}


def test_transient_errors_recover_with_same_key(db_path, tmp_path):
    conn = new_run(db_path, "flaky", 50)
    api = FakeApi(transient_once_ids={"3", "4"}, transient_rate=0.1, seed=11)

    assert process_run("flaky", db_path, api, str(tmp_path), **dict(KW, max_attempts=10)) == "succeeded"

    items = items_by_id(conn, "flaky")
    assert all(r["status"] == "succeeded" for r in items.values())
    assert items["3"]["attempts"] >= 2 and items["4"]["attempts"] >= 2
    # one key per item, reused on every attempt
    per_key = Counter(api.received_keys)
    assert set(per_key) == {f"flaky:{i}" for i in range(50)}
    assert all(per_key[f"flaky:{k}"] == r["attempts"] for k, r in items.items())
    assert load(str(tmp_path), "flaky", "_SUCCESS.json")["failed"] == 0


def test_succeeded_run_processed_again_does_nothing(db_path, tmp_path):
    conn = new_run(db_path, "done", 20)
    assert process_run("done", db_path, FakeApi(), str(tmp_path), **KW) == "succeeded"
    path = os.path.join(tmp_path, "done", "_SUCCESS.json")
    before_bytes, before_mtime = open(path, "rb").read(), os.stat(path).st_mtime_ns
    before = snapshot(conn, "done")

    api = FakeApi()
    assert process_run("done", db_path, api, str(tmp_path), **KW) == "succeeded"
    assert api.received_keys == []
    assert snapshot(conn, "done") == before
    assert open(path, "rb").read() == before_bytes
    assert os.stat(path).st_mtime_ns == before_mtime


# --------------------------------------------------------------------------- threshold


@pytest.mark.parametrize("api_kwargs, reasons", [
    (dict(permanent_ids={"5"}), {"5": "permanent"}),
    (dict(empty_ids={"5"}), {"5": "empty_output"}),
    (dict(always_transient_ids={"5"}), {"5": "max_attempts"}),
])
def test_success_with_failures_within_threshold(db_path, tmp_path, api_kwargs, reasons):
    # 1/200 = 0.5%: exactly at the threshold still counts as success
    conn = new_run(db_path, "within", 200)
    assert process_run("within", db_path, FakeApi(**api_kwargs), str(tmp_path), **KW) == "succeeded"

    assert not os.path.exists(os.path.join(tmp_path, "within", "_FAILED.json"))
    m = load(str(tmp_path), "within", "_SUCCESS.json")
    assert (m["status"], m["total"], m["succeeded"], m["failed"]) == ("succeeded", 200, 199, 1)
    assert m["failure_ratio"] == pytest.approx(0.005)
    assert {f["item_id"]: f["reason"].split(":")[0] for f in m["failed_items"]} == reasons
    assert store.counts(conn, "within") == {"pending": 0, "in_progress": 0,
                                            "succeeded": 199, "failed": 1}


def test_one_failure_over_threshold_fails_run(db_path, tmp_path):
    # 2/200 = 1%: mixed reasons all count toward the ratio
    new_run(db_path, "over", 200)
    api = FakeApi(permanent_ids={"5"}, always_transient_ids={"6"})
    assert process_run("over", db_path, api, str(tmp_path), **KW) == "failed"
    assert not os.path.exists(os.path.join(tmp_path, "over", "_SUCCESS.json"))
    m = load(str(tmp_path), "over", "_FAILED.json")
    assert (m["status"], m["failed"], m["failure_ratio"]) == ("failed", 2, 0.01)


# --------------------------------------------------------------------------- slow worker


def test_slow_worker_lease_expires_and_late_result_is_discarded(db_path, tmp_path):
    """Item 7 is slower than its lease once: another worker takes it over and the
    slow worker's late result must not overwrite the current holder's result."""
    conn = new_run(db_path, "slow", 50)
    api = ScriptedApi(slow={"7": (0.8, "once")})

    t0 = time.monotonic()
    status = process_run("slow", db_path, api, str(tmp_path), lease_seconds=0.3, **KW)
    assert status == "succeeded"

    item = items_by_id(conn, "slow")["7"]
    assert item["status"] == "succeeded"
    assert item["attempts"] == 2
    assert item["output"] == "result:in7"           # the second (current) holder's result
    assert api.calls["7"] == 2
    assert [k for k in api.keys if k == "slow:7"] == ["slow:7", "slow:7"]
    # the other items were not held back by the slow one
    assert all(api.calls[str(i)] == 1 for i in range(50) if i != 7)
    # process_run waits for the slow thread before returning, but no longer than that
    assert time.monotonic() - t0 < 5
    assert load(str(tmp_path), "slow", "_SUCCESS.json")["failed"] == 0


def test_item_always_slower_than_lease_fails_and_run_finishes(db_path, tmp_path):
    conn = new_run(db_path, "always-slow", 200)
    api = ScriptedApi(slow={"7": (1.2, "always")})

    status = process_run("always-slow", db_path, api, str(tmp_path), lease_seconds=0.3, **KW)

    item = items_by_id(conn, "always-slow")["7"]
    assert item["status"] == "failed"
    assert item["error"] == "max_attempts: lease expired"
    assert item["attempts"] == KW["max_attempts"]
    assert item["output"] is None                    # no late result slipped in
    assert api.calls["7"] == KW["max_attempts"]
    assert status == "succeeded"                     # 1/200 is within the threshold
    m = load(str(tmp_path), "always-slow", "_SUCCESS.json")
    assert m["failed_items"] == [{"item_id": "7", "reason": "max_attempts: lease expired",
                                  "attempts": KW["max_attempts"]}]


# --------------------------------------------------------------------------- failed run again


def test_failed_run_triggered_again_is_not_reprocessed(db_path, tmp_path):
    out = str(tmp_path)
    conn = new_run(db_path, "2026-12", 100)
    first = FakeApi(permanent_ids={"1", "2"})
    assert process_run("2026-12", db_path, first, out, **KW) == "failed"
    path = os.path.join(out, "2026-12", "_FAILED.json")
    before_bytes, before_mtime = open(path, "rb").read(), os.stat(path).st_mtime_ns
    before = snapshot(conn, "2026-12")

    # trigger again, now with an API that would succeed on everything
    again = FakeApi()
    assert process_run("2026-12", db_path, again, out, **KW) == "failed"
    # requesting the same run id again (even with another item list) is ignored
    assert not store.create_run(conn, "2026-12", [(str(i), "x") for i in range(250)])
    assert process_run("2026-12", db_path, again, out, **KW) == "failed"

    assert again.received_keys == []
    assert snapshot(conn, "2026-12") == before
    assert open(path, "rb").read() == before_bytes
    assert os.stat(path).st_mtime_ns == before_mtime
    assert sorted(os.listdir(os.path.join(out, "2026-12"))) == ["_FAILED.json"]

    # a person retries with a new run id: processed on its own, old run untouched
    new_run(db_path, "2026-12-retry1", 100)
    retry = FakeApi()
    assert process_run("2026-12-retry1", db_path, retry, out, **KW) == "succeeded"
    assert {k.split(":")[0] for k in retry.received_keys} == {"2026-12-retry1"}
    assert snapshot(conn, "2026-12") == before
    assert open(path, "rb").read() == before_bytes
    assert os.path.exists(os.path.join(out, "2026-12-retry1", "_SUCCESS.json"))


def test_cli_failed_run_triggered_again(tmp_path, capsys):
    args = ["demo", "--items", "200", "--run-id", "cli", "--db", str(tmp_path / "b.db"),
            "--out", str(tmp_path / "runs"), "--transient-rate", "0", "--backoff", "0.001",
            "--bad-items"]
    assert main(args) == 0
    first = capsys.readouterr().out
    assert "run cli: created" in first and "status: failed" in first
    manifest = tmp_path / "runs" / "cli" / "_FAILED.json"
    before = manifest.read_bytes()

    assert main(args) == 0
    second = capsys.readouterr().out
    assert "run cli: already exists" in second
    assert "run already finalized as 'failed' (not reprocessed)" in second
    assert f"manifest: {manifest}" in second
    assert manifest.read_bytes() == before


# --------------------------------------------------------------------------- concurrency


def test_two_executions_same_run_id_in_parallel(db_path, tmp_path):
    out = str(tmp_path)
    conn = new_run(db_path, "dup", 300)
    apis = [FakeApi(latency=(0.003, 0.008), seed=s) for s in (1, 2)]
    results, errors = [None, None], []
    barrier = threading.Barrier(2)

    def go(i):
        try:
            barrier.wait()
            results[i] = process_run("dup", db_path, apis[i], out,
                                     **dict(KW, concurrency=4))
        except BaseException as e:  # surface in the main thread
            errors.append(e)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors
    assert results == ["succeeded", "succeeded"]

    # both executions really did work, and no item was processed twice
    assert apis[0].received_keys and apis[1].received_keys
    all_keys = apis[0].received_keys + apis[1].received_keys
    assert sorted(all_keys) == sorted(f"dup:{i}" for i in range(300))
    assert all(r["attempts"] == 1 for r in items_by_id(conn, "dup").values())
    # finalized once, one manifest, no leftover temp files
    assert sorted(os.listdir(os.path.join(out, "dup"))) == ["_SUCCESS.json"]
    m = load(out, "dup", "_SUCCESS.json")
    assert (m["total"], m["succeeded"]) == (300, 300)
    assert m["finished_at"] == store.get_run(conn, "dup")["finished_at"]


def test_two_processes_same_run_id_in_parallel(tmp_path):
    db, out = str(tmp_path / "b.db"), str(tmp_path / "runs")
    cmd = [sys.executable, "-m", "batchrun", "demo", "--items", "300", "--run-id", "dup",
           "--db", db, "--out", out, "--transient-rate", "0", "--concurrency", "10",
           "--backoff", "0.001"]
    procs = [subprocess.Popen(cmd, cwd=REPO_ROOT, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) for _ in range(2)]
    outputs = [p.communicate(timeout=60) for p in procs]

    for p, (stdout, stderr) in zip(procs, outputs):
        assert p.returncode == 0, stderr
        assert "status: succeeded" in stdout
    created = [o for o, _ in outputs if "run dup: created" in o]
    assert len(created) == 1                       # only one request stored the run

    conn = connect(db)
    items = items_by_id(conn, "dup")
    assert len(items) == 300
    assert all(r["status"] == "succeeded" and r["attempts"] == 1 for r in items.values())
    assert sorted(os.listdir(os.path.join(out, "dup"))) == ["_SUCCESS.json"]
    assert load(out, "dup", "_SUCCESS.json")["total"] == 300


# --------------------------------------------------------------------------- crash before manifest


@pytest.mark.parametrize("permanent, status, name", [
    (set(), "succeeded", "_SUCCESS.json"),
    ({"1", "2"}, "failed", "_FAILED.json"),
])
def test_crash_between_db_commit_and_manifest_then_rerun(db_path, tmp_path, monkeypatch,
                                                         permanent, status, name):
    out = str(tmp_path)
    conn = new_run(db_path, "crash", 100)
    real_write = completion._write_atomic

    def crash_mid_write(path, payload):
        # leave a half-written temp file behind, as a killed process would
        with open(os.path.join(os.path.dirname(path), "partial.tmp"), "w") as f:
            f.write('{"run_id": "cra')
        raise Crash("killed after the DB commit, before the manifest")

    os.makedirs(os.path.join(out, "crash"))
    monkeypatch.setattr(completion, "_write_atomic", crash_mid_write)
    with pytest.raises(Crash):
        process_run("crash", db_path, FakeApi(permanent_ids=permanent), out, **KW)

    # the DB says finalized, but the downstream has nothing to start from
    run = store.get_run(conn, "crash")
    assert run["status"] == status and run["finished_at"] is not None
    assert not os.path.exists(os.path.join(out, "crash", "_SUCCESS.json"))
    assert not os.path.exists(os.path.join(out, "crash", "_FAILED.json"))

    # re-execution: nothing is reprocessed, the manifest is rebuilt from the DB
    monkeypatch.setattr(completion, "_write_atomic", real_write)
    api = FakeApi()
    assert process_run("crash", db_path, api, out, **KW) == status
    assert api.received_keys == []
    m = load(out, "crash", name)
    assert m["status"] == status and m["total"] == 100
    assert m["failed"] == len(permanent)
    assert sorted(f["item_id"] for f in m["failed_items"]) == sorted(permanent)
    assert m["finished_at"] == run["finished_at"]   # same finalization, not a new one
    other = "_FAILED.json" if name == "_SUCCESS.json" else "_SUCCESS.json"
    assert not os.path.exists(os.path.join(out, "crash", other))


# --------------------------------------------------------------------------- poisoned items


def test_poisoned_item_with_transient_errors_stops_at_max_attempts(db_path, tmp_path):
    conn = new_run(db_path, "poison", 200)
    api = FakeApi(always_transient_ids={"13"})

    assert process_run("poison", db_path, api, str(tmp_path), **KW) == "succeeded"

    item = items_by_id(conn, "poison")["13"]
    assert item["status"] == "failed"
    assert item["error"] == "max_attempts: timeout for 13"
    assert item["attempts"] == KW["max_attempts"]
    assert Counter(api.received_keys)["poison:13"] == KW["max_attempts"]


def test_poisoned_item_that_crashes_the_process_is_given_up(db_path, tmp_path):
    """Item 13 kills the process every time it is called. Restarting must not loop
    forever: each crash leaves an expired lease, and after max_attempts the item is
    failed and the run finishes."""
    conn = new_run(db_path, "poison", 200)
    api = ScriptedApi(crash={"13"})

    status, executions = None, 0
    while status is None and executions < 10:
        executions += 1
        try:
            status = process_run("poison", db_path, api, str(tmp_path),
                                 lease_seconds=0.5, **KW)
        except Crash:
            assert store.get_run(conn, "poison")["status"] == "running"
            assert not os.path.exists(os.path.join(tmp_path, "poison"))

    assert executions == KW["max_attempts"] + 1      # 3 crashes, then it is given up
    assert status == "succeeded"                     # 1/200 within threshold
    item = items_by_id(conn, "poison")["13"]
    assert item["status"] == "failed"
    assert item["error"] == "max_attempts: lease expired"
    assert item["attempts"] == KW["max_attempts"]
    assert api.calls["13"] == KW["max_attempts"]
    assert set(k for k in api.keys if k.endswith(":13")) == {"poison:13"}
    # every other item was processed exactly once despite the crashes
    assert all(api.calls[str(i)] == 1 for i in range(200) if i != 13)


# --------------------------------------------------------------------------- other edge cases


def test_two_runs_share_output_root(db_path, tmp_path):
    out = str(tmp_path / "runs")
    new_run(db_path, "a", 50)
    new_run(db_path, "b", 50)
    assert process_run("a", db_path, FakeApi(), out, **KW) == "succeeded"
    assert process_run("b", db_path, FakeApi(permanent_ids={"1"}), out, **KW) == "failed"
    assert sorted(os.listdir(out)) == ["a", "b"]
    assert os.listdir(os.path.join(out, "a")) == ["_SUCCESS.json"]
    assert os.listdir(os.path.join(out, "b")) == ["_FAILED.json"]


def test_cli_demo_happy_path(tmp_path, capsys):
    assert main(["demo", "--items", "100", "--run-id", "demo", "--db", str(tmp_path / "b.db"),
                 "--out", str(tmp_path / "runs"), "--transient-rate", "0.1",
                 "--backoff", "0.001"]) == 0
    out = capsys.readouterr().out
    manifest = tmp_path / "runs" / "demo" / "_SUCCESS.json"
    assert "status: succeeded" in out
    assert "counts: succeeded=100 failed=0 pending=0 in_progress=0" in out
    assert f"manifest: {manifest}" in out
    assert json.loads(manifest.read_text())["succeeded"] == 100


def test_cli_unknown_or_invalid_run_id_fails_cleanly(tmp_path, capsys):
    rc = main(["demo", "--items", "5", "--run-id", "../x", "--db", str(tmp_path / "b.db"),
               "--out", str(tmp_path / "runs")])
    assert rc == 1
    assert "invalid run_id" in capsys.readouterr().err
    assert not (tmp_path / "x").exists() and not (tmp_path / "runs").exists()
