from app import outbox
from app.tms import TMS, Limiter

BODY = {"date": "2026-12-23", "slot": "morning"}


def sub(c, tms, tenant, body=BODY, ndr="N00001"):
    return outbox.submit(c, tms, tenant, ndr, "A00001", "reattempt", body)


def one_try_tms(fake):
    return TMS("test-key", base_url=fake.url, limiter=Limiter(limit=10_000), retries=1, backoff=0)


def due_now(c):
    c.execute("UPDATE outbox SET next_try = now()")


def test_write_is_done_and_logged(c, tms, fake, tenant):
    row = sub(c, tms, tenant)
    assert row["status"] == "done" and row["reply"]["next_attempt"]["slot"] == "morning"
    kinds = [r["kind"] for r in c.execute("SELECT kind FROM timeline_events ORDER BY id").fetchall()]
    assert kinds == ["write_done"]


def test_same_decision_twice_is_one_write(c, tms, fake, tenant):
    sub(c, tms, tenant)
    n = len(fake.requests)
    again = sub(c, tms, tenant)
    assert again["status"] == "done"
    assert len(fake.requests) == n                      # no second call to the TMS
    assert len(fake.events["A00001"]) == 1
    assert c.execute("SELECT count(*) AS n FROM outbox").fetchone()["n"] == 1


def test_changed_decision_gets_a_new_key(c, tms, fake, tenant):
    a = sub(c, tms, tenant)
    b = sub(c, tms, tenant, {"date": "2026-12-23", "slot": "evening"})
    assert a["idem_key"] != b["idem_key"]
    assert b["reply"]["next_attempt"]["slot"] == "evening"   # not the old slot
    assert len(fake.events["A00001"]) == 2


def test_lost_reply_is_finished_later_without_a_second_event(c, fake, tenant):
    tms = one_try_tms(fake)
    fake.script = ["lose"]                               # applied, but we got no reply
    first = sub(c, tms, tenant)
    assert first["status"] == "pending" and first["attempts"] == 1
    due_now(c)
    assert outbox.retry_due(c, lambda tid, dl: tms, deadline=1e12) == 1
    row = c.execute("SELECT * FROM outbox").fetchone()
    assert row["status"] == "done"
    assert len(fake.events["A00001"]) == 1               # never applied twice


def test_refusal_is_final(c, tms, fake, tenant):
    row = sub(c, tms, tenant, {"date": "2026-12-23", "slot": "night"})
    assert row["status"] == "failed" and row["error"] == "BAD_SLOT"
    due_now(c)
    assert outbox.retry_due(c, lambda tid, dl: tms, deadline=1e12) == 0


def test_gives_up_after_max_attempts(c, fake, tenant):
    tms = one_try_tms(fake)
    fake.script = [500] * 50
    sub(c, tms, tenant)
    for _ in range(outbox.MAX_ATTEMPTS):
        due_now(c)
        outbox.retry_due(c, lambda tid, dl: tms, deadline=1e12)
    row = c.execute("SELECT * FROM outbox").fetchone()
    assert row["status"] == "failed" and row["error"] == "GAVE_UP"


def test_a_row_owned_by_another_worker_is_left_alone(c, tms, fake, tenant):
    fake.script = [500]
    row = outbox.submit(c, one_try_tms(fake), tenant, "N00001", "A00001", "reattempt", BODY)
    c.execute("UPDATE outbox SET lease_until = now() + interval '1 minute'")
    n = len(fake.requests)
    again = outbox.attempt(c, tms, row["id"])
    assert again["status"] == "pending" and len(fake.requests) == n


def test_reply_for_another_slot_is_flagged(c, tms, fake, tenant):
    fake.replay[outbox.write_key(tenant, "N00001", "reattempt", BODY)] = {
        "next_attempt": {"date": "2026-12-22", "slot": "evening"}}
    row = sub(c, tms, tenant)
    assert row["status"] == "failed" and row["error"] == "REPLY_MISMATCH"
