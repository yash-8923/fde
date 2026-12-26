import os

import pytest

from app import db
from app.tms import TMS, Limiter
from tests.fake_tms import FakeTMS


@pytest.fixture
def fake():
    f = FakeTMS()
    yield f
    f.close()


@pytest.fixture
def tms(fake):
    return TMS("test-key", base_url=fake.url, limiter=Limiter(limit=10_000), backoff=0, sleep=lambda s: None)


@pytest.fixture
def c(monkeypatch):
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("set TEST_DATABASE_URL to run the database tests")
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("APP_SECRET", "test-secret")
    db.init_db()
    conn = db.connect()
    conn.execute("TRUNCATE tenants, ndrs, timeline_events, outbox, conversations, messages, opt_outs")
    yield conn
    conn.close()


@pytest.fixture
def tenant(c):
    return db.ensure_tenant(c, "test-key", poll=True)
