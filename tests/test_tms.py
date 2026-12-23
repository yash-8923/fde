import time

import pytest

from app.tms import TMS, Limiter, OutOfBudget, TMSError, TMSUnavailable


def test_read_is_retried_after_500(tms, fake):
    fake.script = [500, 500]
    assert tms.list_ndrs(1)["total"] == 120
    assert len(fake.requests) == 3


def test_429_is_retried(tms, fake):
    fake.script = [429]
    assert tms.list_ndrs(1)["page"] == 1
    assert len(fake.requests) == 2


def test_gives_up_after_all_retries(tms, fake):
    fake.script = [500] * 4
    with pytest.raises(TMSUnavailable):
        tms.list_ndrs(1)


def test_refusal_is_not_retried(tms, fake):
    with pytest.raises(TMSError) as e:
        tms.write("A00001", "reattempt", {"date": "2026-12-23", "slot": "night"}, "k1")
    assert e.value.code == "BAD_SLOT"
    assert len(fake.requests) == 1


def test_lost_reply_then_retry_with_same_key_applies_once(tms, fake):
    fake.script = ["lose"]  # the TMS applies the write, then answers 500
    body = {"date": "2026-12-23", "slot": "morning"}
    reply = tms.write("A00001", "reattempt", body, "k1")
    assert reply["next_attempt"]["slot"] == "morning"
    assert len(fake.events["A00001"]) == 1


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.now += s


def test_limiter_never_exceeds_limit_in_any_window():
    clock = Clock()
    lim = Limiter(limit=5, window=10, clock=clock, sleep=clock.sleep)
    stamps = []
    for _ in range(23):
        lim.acquire()
        stamps.append(clock.now)
    for t in stamps:
        assert sum(t <= s < t + 10 for s in stamps) <= 5


def test_limiter_reserve_keeps_room_for_customers():
    clock = Clock()
    lim = Limiter(limit=5, window=10, clock=clock, sleep=clock.sleep)
    for _ in range(3):
        lim.acquire(reserve=2)       # polling may use 3 of 5
    start = clock.now
    lim.acquire(reserve=2)           # the 4th polling request must wait
    assert clock.now > start
    lim2 = Limiter(limit=5, window=10, clock=Clock(), sleep=lambda s: None)
    for _ in range(3):
        lim2.acquire(reserve=2)
    lim2.acquire()                   # a customer write still goes at once
    lim2.acquire()


def test_limiter_stops_when_deadline_is_too_close():
    clock = Clock()
    lim = Limiter(limit=1, window=60, clock=clock, sleep=clock.sleep)
    lim.acquire()
    with pytest.raises(OutOfBudget):
        lim.acquire(deadline=clock.now + 5)


def test_client_stops_retry_wait_at_deadline(fake):
    fake.script = [500, 500, 500]
    slow = TMS("k", base_url=fake.url, limiter=Limiter(limit=10_000), backoff=100,
               deadline=time.monotonic() + 1, sleep=lambda s: None)
    with pytest.raises(OutOfBudget):
        slow.list_ndrs(1)
