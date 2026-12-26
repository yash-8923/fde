import pytest
from fastapi.testclient import TestClient

from app import db, tick
from app.tms import OutOfBudget


def count(c, table="ndrs"):
    return c.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]


def tenant_row(c):
    return c.execute("SELECT * FROM tenants").fetchone()


def test_first_tick_stores_ndrs_once(c, tms, fake, tenant):
    r = tick.run(c, lambda tid, dl: tms)
    assert count(c) == 120 and r["new_ndrs"] >= 120
    assert tick.run(c, lambda tid, dl: tms)["new_ndrs"] == 0
    received = c.execute("SELECT count(*) AS n FROM timeline_events WHERE kind = 'ndr_received'").fetchone()["n"]
    assert received == 120                               # one for each NDR, no repeats


def test_new_ndr_at_the_end_is_found(c, tms, fake, tenant):
    fake.ndrs = [fake.make(i) for i in range(500)]      # 10 pages
    c.execute("UPDATE tenants SET last_sweep_at = now()")   # the full read is not due
    tick.run(c, lambda tid, dl: tms)
    assert count(c) == 200                               # page 1 and the last 3 pages
    fake.add_ndr()
    assert tick.run(c, lambda tid, dl: tms)["new_ndrs"] == 1


def test_sweep_resumes_where_it_stopped(c, tms, fake, tenant):
    fake.ndrs = [fake.make(i) for i in range(500)]
    real = tms.list_ndrs
    calls = []

    def stop_after_three(page, status="open", reserve=0):
        calls.append(page)
        if len(calls) > 3:
            raise OutOfBudget("test")
        return real(page, status, reserve)

    tms.list_ndrs = stop_after_three
    with pytest.raises(OutOfBudget):
        tick.sweep(c, tms, tenant_row(c))
    assert tenant_row(c)["sweep_page"] == 4              # saved
    tms.list_ndrs = real
    tick.sweep(c, tms, tenant_row(c))
    assert count(c) == 500
    t = tenant_row(c)
    assert t["sweep_page"] == 1 and t["last_sweep_at"] is not None
    assert tick.sweep(c, tms, tenant_row(c)) == 0        # not due again for 30 minutes


def test_a_second_tick_at_the_same_time_skips(c, tms, tenant):
    other = db.connect()
    other.execute("SELECT pg_advisory_lock(%s)", (tick.LOCK_ID,))
    try:
        assert tick.run(c, lambda tid, dl: tms) == {"skipped": "another tick is running"}
    finally:
        other.close()


def test_tick_endpoint(monkeypatch, fake, c):
    from app.main import app
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    monkeypatch.setenv("TMS_API_KEY", "test-key")
    monkeypatch.setenv("TMS_BASE_URL", fake.url)
    with TestClient(app) as client:
        assert client.get("/health").json() == {"ok": True}
        assert client.post("/internal/tick").status_code == 401
        assert client.post("/internal/tick", headers={"X-Cron-Secret": "wrong"}).status_code == 401
        ok = client.post("/internal/tick", headers={"X-Cron-Secret": "s3cret"})
        assert ok.status_code == 200 and ok.json()["new_ndrs"] == 120


def test_status_endpoint(monkeypatch, fake, c):
    from app.main import app
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    monkeypatch.setenv("TMS_API_KEY", "test-key")
    monkeypatch.setenv("TMS_BASE_URL", fake.url)
    with TestClient(app) as client:
        assert client.get("/internal/status").status_code == 401
        client.post("/internal/tick", headers={"X-Cron-Secret": "s3cret"})
        r = client.get("/internal/status", headers={"X-Cron-Secret": "s3cret"}).json()
        assert r["ndrs"] == 120 and r["outbox"] == {} and r["tenants"][0]["poll"] is True
