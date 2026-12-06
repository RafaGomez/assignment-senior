"""A fake external API: sleeps, sometimes fails, requires an idempotency key."""
import random
import threading
import time


class TransientError(Exception):
    """Worth retrying (timeout, 5xx, rate limit)."""


class PermanentError(Exception):
    """Not worth retrying (bad input)."""


class FakeApi:
    def __init__(self, latency=(0.0, 0.0), transient_rate=0.0, permanent_ids=(),
                 empty_ids=(), transient_once_ids=(), always_transient_ids=(), seed=0):
        self.latency = latency
        self.transient_rate = transient_rate
        self.permanent_ids = set(permanent_ids)
        self.empty_ids = set(empty_ids)
        self.transient_once_ids = set(transient_once_ids)
        self.always_transient_ids = set(always_transient_ids)
        self._rng = random.Random(seed)
        self._lock = threading.Lock()
        self._in_flight = 0
        self.max_in_flight = 0
        self.received_keys = []          # every idempotency key, in call order
        self._seen_once = set()

    def call(self, item_id, payload, idempotency_key):
        if not idempotency_key:
            raise ValueError("idempotency_key is required")
        with self._lock:
            self.received_keys.append(idempotency_key)
            self._in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self._in_flight)
            lo, hi = self.latency
            delay = self._rng.uniform(lo, hi) if hi > lo else lo
            roll = self._rng.random()
            first_time = item_id not in self._seen_once
            self._seen_once.add(item_id)
        try:
            if delay:
                time.sleep(delay)
            if item_id in self.permanent_ids:
                raise PermanentError(f"bad input for {item_id}")
            if item_id in self.always_transient_ids:
                raise TransientError(f"timeout for {item_id}")
            if item_id in self.transient_once_ids and first_time:
                raise TransientError(f"timeout for {item_id}")
            if roll < self.transient_rate:
                raise TransientError(f"random timeout for {item_id}")
            if item_id in self.empty_ids:
                return ""
            return f"result:{payload}"
        finally:
            with self._lock:
                self._in_flight -= 1
