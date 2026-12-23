"""Writes to the TMS that survive lost replies, restarts and repeats.

Flow: save the write and its key, claim it with a lease, send it, save the result.
A retry always uses the same key, so the TMS replays the first result and never applies it twice.
"""
import hashlib, json, random, time

from psycopg.types.json import Jsonb

from .db import add_event
from .tms import OutOfBudget, TMSError, TMSUnavailable

MAX_ATTEMPTS = 8
LEASE_SECONDS = 60


def write_key(tenant_id, ndr_id, action, body):
    """The same decision gives the same key. A changed decision gives a new key.
    (The TMS ignores a changed body that comes with an old key.)"""
    raw = json.dumps([tenant_id, ndr_id, action, body], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "ndr-" + hashlib.sha256(raw.encode()).hexdigest()[:40]


def submit(c, tms, tenant_id, ndr_id, awb, action, body):
    """Save the write once and try it. Returns the outbox row (check row['status'])."""
    key = write_key(tenant_id, ndr_id, action, body)
    c.execute("INSERT INTO outbox (tenant_id, ndr_id, awb, action, body, idem_key) "
              "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (idem_key) DO NOTHING",
              (tenant_id, ndr_id, awb, action, Jsonb(body), key))
    row = c.execute("SELECT id FROM outbox WHERE idem_key = %s", (key,)).fetchone()
    return attempt(c, tms, row["id"])


def attempt(c, tms, outbox_id):
    row = c.execute(
        "UPDATE outbox SET lease_until = now() + make_interval(secs => %s), updated_at = now() "
        "WHERE id = %s AND status = 'pending' AND (lease_until IS NULL OR lease_until < now()) RETURNING *",
        (LEASE_SECONDS, outbox_id)).fetchone()
    if row is None:  # done, failed, or another worker owns it
        return c.execute("SELECT * FROM outbox WHERE id = %s", (outbox_id,)).fetchone()
    try:
        reply = tms.write(row["awb"], row["action"], row["body"], row["idem_key"])
    except TMSError as e:  # the TMS said no, for example BAD_DATE or OPTED_OUT
        return _finish(c, row, "failed", error=e.code, event="write_refused", message=e.message)
    except OutOfBudget:  # no time left in this job: try again next time, no penalty
        return c.execute("UPDATE outbox SET lease_until = NULL WHERE id = %s RETURNING *", (row["id"],)).fetchone()
    except TMSUnavailable as e:
        return _retry_later(c, row, str(e))
    if row["action"] == "reattempt" and isinstance(reply, dict) and \
            (reply.get("next_attempt") or {}) != {"date": row["body"].get("date"), "slot": row["body"].get("slot")}:
        return _finish(c, row, "failed", reply=reply, error="REPLY_MISMATCH", event="write_mismatch")
    return _finish(c, row, "done", reply=reply, event="write_done")


def _finish(c, row, status, reply=None, error=None, event="", message=""):
    out = c.execute("UPDATE outbox SET status = %s, reply = %s, error = %s, lease_until = NULL, updated_at = now() "
                    "WHERE id = %s RETURNING *",
                    (status, Jsonb(reply) if reply is not None else None, error, row["id"])).fetchone()
    add_event(c, row["tenant_id"], row["ndr_id"], event, action=row["action"], error=error, message=message)
    return out


def _retry_later(c, row, reason):
    attempts = row["attempts"] + 1
    if attempts >= MAX_ATTEMPTS:
        out = c.execute("UPDATE outbox SET attempts = %s WHERE id = %s RETURNING *", (attempts, row["id"])).fetchone()
        return _finish(c, out, "failed", error="GAVE_UP", event="write_gave_up", message=reason)
    delay = min(300, 5 * 2 ** attempts) * random.uniform(0.7, 1.3)
    out = c.execute("UPDATE outbox SET attempts = %s, next_try = now() + make_interval(secs => %s), "
                    "lease_until = NULL, error = %s, updated_at = now() WHERE id = %s RETURNING *",
                    (attempts, delay, reason[:300], row["id"])).fetchone()
    add_event(c, row["tenant_id"], row["ndr_id"], "write_retry_later", action=row["action"], attempts=attempts)
    return out


def retry_due(c, make_tms, deadline, limit=20):
    """Try again every pending write that is due. Returns how many it touched."""
    ids = [r["id"] for r in c.execute(
        "SELECT id FROM outbox WHERE status = 'pending' AND next_try <= now() "
        "AND (lease_until IS NULL OR lease_until < now()) ORDER BY next_try LIMIT %s", (limit,)).fetchall()]
    done = 0
    for oid in ids:
        if time.monotonic() > deadline:
            break
        row = c.execute("SELECT tenant_id FROM outbox WHERE id = %s", (oid,)).fetchone()
        attempt(c, make_tms(row["tenant_id"], deadline), oid)
        done += 1
    return done
