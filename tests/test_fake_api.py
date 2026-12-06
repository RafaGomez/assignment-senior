import threading

import pytest

from batchrun.fake_api import FakeApi, PermanentError, TransientError


def test_success_and_key_recorded():
    api = FakeApi()
    assert api.call("1", "x", "r:1") == "result:x"
    assert api.received_keys == ["r:1"]


def test_requires_key():
    with pytest.raises(ValueError):
        FakeApi().call("1", "x", "")


def test_permanent():
    with pytest.raises(PermanentError):
        FakeApi(permanent_ids={"1"}).call("1", "x", "r:1")


def test_empty():
    assert FakeApi(empty_ids={"1"}).call("1", "x", "r:1") == ""


def test_transient_once_then_ok():
    api = FakeApi(transient_once_ids={"1"})
    with pytest.raises(TransientError):
        api.call("1", "x", "r:1")
    assert api.call("1", "x", "r:1") == "result:x"
    assert api.received_keys == ["r:1", "r:1"]


def test_always_transient_and_rate():
    with pytest.raises(TransientError):
        FakeApi(always_transient_ids={"1"}).call("1", "x", "k")
    with pytest.raises(TransientError):
        FakeApi(transient_rate=1.0).call("1", "x", "k")


def test_seeded_rate_is_deterministic():
    def run(seed):
        api = FakeApi(transient_rate=0.5, seed=seed)
        out = []
        for i in range(30):
            try:
                api.call(str(i), "x", "k"); out.append(True)
            except TransientError:
                out.append(False)
        return out
    assert run(1) == run(1)


def test_in_flight_counter():
    api = FakeApi(latency=(0.05, 0.05))
    ts = [threading.Thread(target=api.call, args=(str(i), "x", f"k{i}")) for i in range(4)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert api.max_in_flight == 4 and api._in_flight == 0
