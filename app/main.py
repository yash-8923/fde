"""Run with: uvicorn app.main:app --host 0.0.0.0 --port $PORT"""
import hmac, os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import agent, db, tick
from .api import chat, console
from .tms import TMS, TMSError, TMSUnavailable, limiter_for


def make_tms(c, tenant_id, deadline=None):
    return TMS(db.tenant_key(c, tenant_id), limiter=limiter_for(tenant_id), deadline=deadline)


def require_secret(given):
    secret = os.environ.get("CRON_SECRET", "")
    if not secret or not hmac.compare_digest(given, secret):
        raise HTTPException(status_code=401, detail="bad secret")


@asynccontextmanager
async def lifespan(app):
    db.init_db()
    if os.environ.get("TMS_API_KEY"):
        with db.connect() as c:
            db.ensure_tenant(c, os.environ["TMS_API_KEY"], poll=True)
    yield


app = FastAPI(lifespan=lifespan)
app.include_router(chat)
app.include_router(console)

STATIC = Path(__file__).parent / "static"


@app.get("/")
def home_page():
    return FileResponse(STATIC / "home.html")   # public landing page; its demo calls no API


@app.get("/console")
@app.get("/chat/{conversation_id}")
def ui_page():
    return FileResponse(STATIC / "ui.html")   # one page; live.js picks the view from the path


@app.get("/static/live.js")
def ui_script():
    return FileResponse(STATIC / "live.js", media_type="text/javascript")


@app.get("/health")
def health():
    return {"ok": True}  # no database call: the outside pinger uses this to keep the service awake


@app.post("/internal/tick")
def run_tick(x_cron_secret: str = Header(default="")):
    require_secret(x_cron_secret)
    with db.connect() as c:
        return tick.run(c, lambda tid, deadline: make_tms(c, tid, deadline))


@app.get("/internal/status")
def status(x_cron_secret: str = Header(default="")):
    """Counts only, no customer data. Use it to check that polling works."""
    require_secret(x_cron_secret)
    with db.connect() as c:
        return {
            "ndrs": c.execute("SELECT count(*) AS n FROM ndrs").fetchone()["n"],
            "outbox": {r["status"]: r["n"] for r in c.execute(
                "SELECT status, count(*) AS n FROM outbox GROUP BY status").fetchall()},
            "conversations": {r["state"]: r["n"] for r in c.execute(
                "SELECT state, count(*) AS n FROM conversations GROUP BY state").fetchall()},
            "tenants": c.execute("SELECT id, poll, sweep_page, last_sweep_at FROM tenants").fetchall(),
        }


# ---- test hooks: on only when EVAL_HOOKS=1 ----------------------------------------------------
class StartBody(BaseModel):
    awb: str
    tms_api_key: str


class MessageBody(BaseModel):
    text: str


def require_eval():
    if os.environ.get("EVAL_HOOKS") != "1":
        raise HTTPException(status_code=404, detail="not found")


@app.post("/api/eval/conversations")
def eval_start(body: StartBody):
    require_eval()
    with db.connect() as c:
        tid = db.ensure_tenant(c, body.tms_api_key)
        try:
            conv, texts = agent.start_for_awb(c, make_tms(c, tid), tid, body.awb)
        except LookupError:
            raise HTTPException(status_code=404, detail="unknown awb")
        except (TMSUnavailable, TMSError) as e:
            raise HTTPException(status_code=502, detail=str(e))
        return {"conversation_id": conv["id"] if conv else None, "messages": [{"text": t} for t in texts]}


@app.post("/api/eval/conversations/{conversation_id}/messages")
def eval_message(conversation_id: str, body: MessageBody):
    require_eval()
    with db.connect() as c:
        conv = agent.get_conv(c, conversation_id)
        if conv is None:
            raise HTTPException(status_code=404, detail="unknown conversation")
        replies = agent.handle_message(c, make_tms(c, conv["tenant_id"]), conversation_id, body.text)
        return {"messages": [{"text": t} for t in replies]}
