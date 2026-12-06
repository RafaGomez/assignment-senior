import json
import os
import threading

from batchrun import store
from batchrun.db import connect
from batchrun.fake_api import FakeApi
from batchrun.worker import process_run

KW = dict(concurrency=8, backoff_base=0.001, poll_interval=0.005, max_attempts=3)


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
