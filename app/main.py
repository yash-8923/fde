"""Run with: uvicorn app.main:app --host 0.0.0.0 --port $PORT"""
import hmac, os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException

from . import db, tick
from .tms import TMS, limiter_for


def make_tms(c, tenant_id, deadline=None):
    return TMS(db.tenant_key(c, tenant_id), limiter=limiter_for(tenant_id), deadline=deadline)


@asynccontextmanager
async def lifespan(app):
    db.init_db()
    if os.environ.get("TMS_API_KEY"):
        with db.connect() as c:
            db.ensure_tenant(c, os.environ["TMS_API_KEY"], poll=True)
    yield


app = FastAPI(lifespan=lifespan)


@app.get("/health")
def health():
    return {"ok": True}  # no database call: the outside pinger uses this to keep the service awake


@app.post("/internal/tick")
def run_tick(x_cron_secret: str = Header(default="")):
    secret = os.environ.get("CRON_SECRET", "")
    if not secret or not hmac.compare_digest(x_cron_secret, secret):
        raise HTTPException(status_code=401, detail="bad secret")
    with db.connect() as c:
        return tick.run(c, lambda tid, deadline: make_tms(c, tid, deadline))
