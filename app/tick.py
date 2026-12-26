"""The background job. An outside cron calls it every minute. It must be safe to repeat."""
import math, time
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from . import agent, outbox
from .db import add_event
from .tms import PER_PAGE, OutOfBudget, TMSError, TMSUnavailable

LOCK_ID = 7_340_001
RESERVE = 14           # polling may use at most (limit - 14) requests a minute; the rest is for customers
TAIL_PAGES = 3         # new NDRs are added at the end of the list
SWEEP_EVERY = 1800     # read the whole list every 30 minutes as a safety net


def ingest(c, tenant_id, items):
    """Store NDRs that are new. Returns how many were new."""
    new = 0
    for it in items:
        row = c.execute(
            "INSERT INTO ndrs (tenant_id, ndr_id, awb, reason_code, data) VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (tenant_id, ndr_id) DO NOTHING RETURNING ndr_id",
            (tenant_id, it["ndr_id"], it["awb"], it.get("reason_code"), Jsonb(it))).fetchone()
        if row:
            new += 1
            add_event(c, tenant_id, it["ndr_id"], "ndr_received", reason=it.get("reason_code"))
    return new


def poll_tail(c, tms, tenant_id):
    """Read page 1 for the total, then the last pages."""
    first = tms.list_ndrs(1, reserve=RESERVE)
    new = ingest(c, tenant_id, first["data"])
    last = max(1, math.ceil(first["total"] / PER_PAGE))
    for page in range(max(2, last - TAIL_PAGES + 1), last + 1):
        new += ingest(c, tenant_id, tms.list_ndrs(page, reserve=RESERVE)["data"])
    return new


def sweep(c, tms, tenant, every=SWEEP_EVERY):
    """Read every page, a few at a time. The page number is saved, so a stop loses nothing."""
    now = datetime.now(timezone.utc)
    page = tenant["sweep_page"]
    if page == 1 and tenant["last_sweep_at"] and (now - tenant["last_sweep_at"]).total_seconds() < every:
        return 0
    new = 0
    while True:
        reply = tms.list_ndrs(page, reserve=RESERVE)  # raises OutOfBudget when the time is used up
        new += ingest(c, tenant["id"], reply["data"])
        if not reply.get("next_page") or not reply["data"]:
            c.execute("UPDATE tenants SET sweep_page = 1, last_sweep_at = now() WHERE id = %s", (tenant["id"],))
            return new
        page = reply["next_page"]
        c.execute("UPDATE tenants SET sweep_page = %s WHERE id = %s", (page, tenant["id"]))


def run(c, make_tms, budget=20.0):
    """make_tms(tenant_id, deadline) returns a TMS client. Stops by itself when the budget ends."""
    if not c.execute("SELECT pg_try_advisory_lock(%s) AS ok", (LOCK_ID,)).fetchone()["ok"]:
        return {"skipped": "another tick is running"}
    try:
        deadline = time.monotonic() + budget
        result = {"new_ndrs": 0, "writes_retried": 0, "problems": []}
        for t in c.execute("SELECT * FROM tenants WHERE poll ORDER BY id").fetchall():
            tms = make_tms(t["id"], deadline)
            for job in (lambda: poll_tail(c, tms, t["id"]), lambda: sweep(c, tms, t)):
                try:
                    result["new_ndrs"] += job()
                except OutOfBudget:
                    break
                except (TMSUnavailable, TMSError) as e:
                    result["problems"].append(f"{t['id']}: {e}")
                    break
        result["writes_retried"] = outbox.retry_due(c, make_tms, deadline)
        result["chats_opened"] = agent.contact_new(c)
        result["writes_finished"] = agent.finalize_writing(c)
        result["reminders"] = agent.remind(c)
        return result
    finally:
        c.execute("SELECT pg_advisory_unlock(%s)", (LOCK_ID,))
