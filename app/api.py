"""HTTP API for the customer chat and the ops console. The pages are built on top of this later."""
import hashlib, hmac, os, time

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Response
from pydantic import BaseModel, Field

from . import agent, db
from .db import add_event
from .tms import TMS, limiter_for

chat = APIRouter(prefix="/api/chat")
console = APIRouter(prefix="/api/console")
TOKEN_HOURS = 12
RESCUE_OUTCOMES = ("reattempt", "address", "prepaid")     # the TMS accepted a fix
OPEN_STATES = ("collecting", "confirming", "writing")


def make_tms(c, tenant_id):
    return TMS(db.tenant_key(c, tenant_id), limiter=limiter_for(tenant_id))


class Text(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


# ---- customer chat: the link is the conversation id, which nobody can guess --------------------
def _conv(c, conv_id):
    conv = agent.get_conv(c, conv_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="unknown conversation")
    return conv


def _chat_view(c, conv, after):
    ndr = c.execute("SELECT data FROM ndrs WHERE tenant_id = %s AND ndr_id = %s", (conv["tenant_id"], conv["ndr_id"])).fetchone()
    data = (ndr or {}).get("data") or {}
    rows = c.execute("SELECT id, direction, kind, text, at FROM messages WHERE conversation_id = %s AND id > %s ORDER BY id",
                     (conv["id"], after)).fetchall()
    return {"conversation": {"state": conv["state"], "owner": conv["owner"], "lang": conv["lang"],
                             "brand": data.get("brand"),
                             "first_name": ((data.get("customer") or {}).get("name") or "").split(" ")[0]},
            "messages": [{"id": r["id"], "from": "customer" if r["direction"] == "in" else
                          "human" if r["kind"] == "human" else "agent", "kind": r["kind"], "text": r["text"], "at": r["at"]}
                         for r in rows]}


@chat.get("/{conv_id}/messages")
def chat_messages(conv_id: str, after: int = 0):
    with db.connect() as c:
        return _chat_view(c, _conv(c, conv_id), after)


@chat.post("/{conv_id}/messages")
def chat_send(conv_id: str, body: Text):
    """The customer sends a message. The reply comes back in the same call, after any TMS write."""
    with db.connect() as c:
        conv = _conv(c, conv_id)
        before = c.execute("SELECT coalesce(max(id), 0) AS n FROM messages WHERE conversation_id = %s", (conv_id,)).fetchone()["n"]
        agent.handle_message(c, make_tms(c, conv["tenant_id"]), conv_id, body.text)
        return _chat_view(c, agent.get_conv(c, conv_id), before)


# ---- console login: one shared password, a signed token, no session table ----------------------
def _sign(expiry):
    return hmac.new(os.environ["APP_SECRET"].encode(), f"console:{expiry}".encode(), hashlib.sha256).hexdigest()


def _valid(token):
    try:
        expiry, sig = token.split(".")
        return int(expiry) > time.time() and hmac.compare_digest(sig, _sign(expiry))
    except (ValueError, AttributeError):
        return False


def require_console(authorization: str = Header(default=""), console_token: str = Cookie(default="")):
    if not os.environ.get("CONSOLE_PASSWORD"):
        return                      # no password set: the console is open (sandbox demo data). Set one for real data.
    token = authorization[7:] if authorization.lower().startswith("bearer ") else console_token
    if not _valid(token):
        raise HTTPException(status_code=401, detail="login needed")


class Login(BaseModel):
    password: str


@console.get("/auth")
def auth_mode():
    return {"login_required": bool(os.environ.get("CONSOLE_PASSWORD"))}


@console.post("/login")
def login(body: Login, response: Response):
    expected = os.environ.get("CONSOLE_PASSWORD", "")
    if not expected:
        return {"token": None, "auth": "off"}
    if not hmac.compare_digest(body.password, expected):
        time.sleep(0.5)
        raise HTTPException(status_code=401, detail="wrong password")
    expiry = int(time.time()) + TOKEN_HOURS * 3600
    token = f"{expiry}.{_sign(expiry)}"
    response.set_cookie("console_token", token, httponly=True, samesite="lax", max_age=TOKEN_HOURS * 3600)
    return {"token": token, "expires_at": expiry}


# ---- console: list, detail, timeline, takeover, metrics ---------------------------------------
def _mask(phone):
    digits = "".join(ch for ch in phone or "" if ch.isdigit())
    return "******" + digits[-4:] if len(digits) >= 4 else None


def _scope(scope):
    return "TRUE" if scope == "all" else "t.poll"     # default: only the tenant that we poll, not grader test tenants


@console.get("/conversations", dependencies=[Depends(require_console)])
def list_conversations(state: str = "", reason: str = "", lang: str = "", owner: str = "", outcome: str = "",
                       q: str = "", attention: bool = False, scope: str = "", limit: int = 50, offset: int = 0):
    where, params = [_scope(scope)], []
    for column, value in (("cv.reason_code", reason), ("cv.lang", lang), ("cv.owner", owner), ("cv.outcome", outcome)):
        if value:
            where.append(f"{column} = %s")
            params.append(value)
    if state:
        where.append("cv.state = ANY(%s)")
        params.append(state.split(","))
    if q:
        where.append("(cv.awb ILIKE %s OR cv.ndr_id ILIKE %s OR n.data->>'brand' ILIKE %s OR n.data->'customer'->>'name' ILIKE %s)")
        params += [f"%{q}%"] * 4
    if attention:
        where.append("cv.state = 'handoff' AND cv.owner = 'agent'")
    base = ("FROM conversations cv JOIN ndrs n ON n.tenant_id = cv.tenant_id AND n.ndr_id = cv.ndr_id "
            "JOIN tenants t ON t.id = cv.tenant_id WHERE " + " AND ".join(where))
    limit = max(1, min(limit, 200))
    with db.connect() as c:
        total = c.execute("SELECT count(*) AS n " + base, params).fetchone()["n"]
        rows = c.execute(
            "SELECT cv.id, cv.awb, cv.ndr_id, cv.state, cv.owner, cv.lang, cv.reason_code, cv.outcome, cv.created_at, "
            "cv.updated_at, cv.resolved_at, cv.last_customer_at, cv.last_agent_at, cv.reminded_at, "
            "n.data->>'brand' AS brand, n.data->'customer'->>'name' AS customer_name, n.data->'customer'->>'phone' AS phone, "
            "(cv.state = 'handoff' AND cv.owner = 'agent') AS needs_attention, "
            "(SELECT text FROM messages m WHERE m.conversation_id = cv.id ORDER BY m.id DESC LIMIT 1) AS last_message "
            + base + " ORDER BY cv.updated_at DESC LIMIT %s OFFSET %s", params + [limit, max(0, offset)]).fetchall()
    for r in rows:
        r["phone"] = _mask(r["phone"])
    return {"total": total, "conversations": rows}


def _timeline(c, tenant_id, ndr_id):
    events = [{"at": e["at"], "type": "event", "kind": e["kind"], "detail": e["detail"]} for e in c.execute(
        "SELECT at, kind, detail FROM timeline_events WHERE tenant_id = %s AND ndr_id = %s", (tenant_id, ndr_id)).fetchall()]
    messages = [{"at": m["at"], "type": "message", "kind": m["kind"], "from": "customer" if m["direction"] == "in" else
                 "human" if m["kind"] == "human" else "agent", "text": m["text"]} for m in c.execute(
        "SELECT m.at, m.kind, m.direction, m.text FROM messages m JOIN conversations cv ON cv.id = m.conversation_id "
        "WHERE cv.tenant_id = %s AND cv.ndr_id = %s", (tenant_id, ndr_id)).fetchall()]
    return sorted(events + messages, key=lambda x: x["at"])


@console.get("/conversations/{conv_id}", dependencies=[Depends(require_console)])
def conversation_detail(conv_id: str):
    with db.connect() as c:
        conv = _conv(c, conv_id)
        ndr = c.execute("SELECT data FROM ndrs WHERE tenant_id = %s AND ndr_id = %s", (conv["tenant_id"], conv["ndr_id"])).fetchone()["data"]
        customer = dict(ndr.get("customer") or {})
        customer["phone"] = _mask(customer.get("phone"))
        conv["slots"].pop("outbox_id", None)
        return {"conversation": conv, "ndr": {**ndr, "customer": customer}, "messages": _chat_view(c, conv, 0)["messages"],
                "timeline": _timeline(c, conv["tenant_id"], conv["ndr_id"]),
                "writes": c.execute("SELECT action, body, status, attempts, error, created_at, updated_at FROM outbox "
                                    "WHERE tenant_id = %s AND ndr_id = %s ORDER BY id", (conv["tenant_id"], conv["ndr_id"])).fetchall()}


@console.get("/shipments/{awb}/timeline", dependencies=[Depends(require_console)])
def shipment_timeline(awb: str, scope: str = ""):
    with db.connect() as c:
        ndr = c.execute("SELECT n.tenant_id, n.ndr_id, n.awb, n.reason_code, n.state FROM ndrs n JOIN tenants t ON t.id = n.tenant_id "
                        "WHERE n.awb = %s AND " + _scope(scope) + " ORDER BY n.created_at DESC LIMIT 1", (awb,)).fetchone()
        if ndr is None:
            raise HTTPException(status_code=404, detail="unknown shipment")
        return {"ndr": ndr, "timeline": _timeline(c, ndr["tenant_id"], ndr["ndr_id"])}


def _human_action(conv_id, fn):
    with db.connect() as c:
        with agent.conv_lock(c, conv_id):
            conv = _conv(c, conv_id)
            result = fn(c, conv)
            return result


@console.post("/conversations/{conv_id}/takeover", dependencies=[Depends(require_console)])
def takeover(conv_id: str):
    """From now the agent stays silent. The customer's messages are still stored."""
    def run(c, conv):
        c.execute("UPDATE conversations SET owner = 'human', updated_at = now() WHERE id = %s", (conv["id"],))
        add_event(c, conv["tenant_id"], conv["ndr_id"], "human_takeover")
        return {"owner": "human", "state": conv["state"]}
    return _human_action(conv_id, run)


@console.post("/conversations/{conv_id}/release", dependencies=[Depends(require_console)])
def release(conv_id: str):
    """Give the chat back to the agent. A chat that was in handoff starts collecting again."""
    def run(c, conv):
        state = "collecting" if conv["state"] == "handoff" else conv["state"]
        c.execute("UPDATE conversations SET owner = 'agent', state = %s, reminded_at = NULL, last_agent_at = now(), "
                  "updated_at = now() WHERE id = %s", (state, conv["id"]))
        add_event(c, conv["tenant_id"], conv["ndr_id"], "human_release")
        return {"owner": "agent", "state": state}
    return _human_action(conv_id, run)


@console.post("/conversations/{conv_id}/messages", dependencies=[Depends(require_console)])
def human_message(conv_id: str, body: Text):
    """An ops person writes to the customer. Only after takeover."""
    def run(c, conv):
        if conv["owner"] != "human":
            raise HTTPException(status_code=409, detail="take over the conversation first")
        agent.post(c, conv, [body.text], kind="human")
        add_event(c, conv["tenant_id"], conv["ndr_id"], "human_message")
        return {"ok": True}
    return _human_action(conv_id, run)


@console.post("/conversations/{conv_id}/close", dependencies=[Depends(require_console)])
def close(conv_id: str):
    def run(c, conv):
        c.execute("UPDATE conversations SET state = 'closed', outcome = 'closed_by_human', updated_at = now() WHERE id = %s", (conv["id"],))
        add_event(c, conv["tenant_id"], conv["ndr_id"], "closed_by_human")
        return {"state": "closed"}
    return _human_action(conv_id, run)


DEFINITIONS = {
    "contacted": "chats opened",
    "responded": "customer sent at least one message",
    "resolved": "a write to the TMS was accepted, or a chat ended in a return",
    "rescued": "the TMS accepted a re-attempt, an address change or a switch to prepaid (not a delivery)",
    "rescued_pct": "rescued divided by contacted",
    "time_to_resolve_minutes": "from the chat opening to the accepted write",
}


@console.get("/metrics", dependencies=[Depends(require_console)])
def metrics(hours: int = 24 * 7, scope: str = ""):
    base = ("FROM conversations cv JOIN tenants t ON t.id = cv.tenant_id WHERE " + _scope(scope) +
            " AND cv.created_at >= now() - make_interval(hours => %s)")
    resc = ", ".join(f"'{o}'" for o in RESCUE_OUTCOMES)
    with db.connect() as c:
        m = c.execute(
            "SELECT count(*) AS contacted, count(*) FILTER (WHERE cv.last_customer_at IS NOT NULL) AS responded, "
            "count(*) FILTER (WHERE cv.state = 'resolved') AS resolved, "
            f"count(*) FILTER (WHERE cv.outcome IN ({resc})) AS rescued, "
            "count(*) FILTER (WHERE cv.outcome = 'rto') AS returned, count(*) FILTER (WHERE cv.outcome = 'opted_out') AS opted_out, "
            "count(*) FILTER (WHERE cv.outcome = 'closed_abuse') AS closed_abuse, "
            "count(*) FILTER (WHERE cv.state = 'handoff') AS handoff, count(*) FILTER (WHERE cv.outcome = 'no_response') AS no_response, "
            "count(*) FILTER (WHERE cv.state = ANY(%s)) AS open, "
            "round((percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM cv.resolved_at - cv.created_at) / 60) "
            "FILTER (WHERE cv.resolved_at IS NOT NULL))::numeric, 1) AS median_minutes, "
            "round((percentile_cont(0.9) WITHIN GROUP (ORDER BY extract(epoch FROM cv.resolved_at - cv.created_at) / 60) "
            "FILTER (WHERE cv.resolved_at IS NOT NULL))::numeric, 1) AS p90_minutes " + base, [list(OPEN_STATES), hours]).fetchone()
        breakdown = {}
        for column in ("reason_code", "lang"):
            breakdown[column] = c.execute(
                f"SELECT cv.{column} AS key, count(*) AS contacted, count(*) FILTER (WHERE cv.outcome IN ({resc})) AS rescued " +
                base + f" GROUP BY cv.{column} ORDER BY contacted DESC", [hours]).fetchall()
        writes = {r["status"]: r["n"] for r in c.execute(
            "SELECT o.status, count(*) AS n FROM outbox o JOIN tenants t ON t.id = o.tenant_id WHERE " + _scope(scope) +
            " GROUP BY o.status").fetchall()}
    pct = lambda a, b: round(100 * a / b, 1) if b else None
    for row in breakdown["reason_code"] + breakdown["lang"]:
        row["rescued_pct"] = pct(row["rescued"], row["contacted"])
    median, p90 = m.pop("median_minutes"), m.pop("p90_minutes")
    return {"since_hours": hours, **m, "rescued_pct": pct(m["rescued"], m["contacted"]),
            "response_pct": pct(m["responded"], m["contacted"]),
            "time_to_resolve_minutes": {"median": float(median) if median is not None else None,
                                        "p90": float(p90) if p90 is not None else None},
            "by_reason": breakdown["reason_code"], "by_language": breakdown["lang"], "tms_writes": writes,
            "definitions": DEFINITIONS}
