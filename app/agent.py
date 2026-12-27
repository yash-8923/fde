"""The conversation engine. Code decides every step and every reply; the LLM only reads intent."""
import hashlib, os, re, secrets
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

from psycopg.types.json import Jsonb

from . import lang as L, outbox, understand
from .db import add_event
from .tms import OutOfBudget, TMSError, TMSUnavailable

IST = timezone(timedelta(hours=5, minutes=30))
OPEN_STATES = ("collecting", "confirming", "writing")
SILENT_STATES = ("opted_out", "closed", "handoff")
INFO_INTENTS = ("reschedule", "change_address", "deny_no", "confirm_yes", "unclear", None)
REASON_WANT = {"CUSTOMER_NOT_REACHABLE": "reschedule", "FUTURE_DELIVERY_REQUESTED": "reschedule",
               "ADDRESS_ISSUE": "address"}
FAIL_KEY = {"CUSTOMER_NOT_REACHABLE": "fail_not_reachable", "ADDRESS_ISSUE": "fail_address",
            "FUTURE_DELIVERY_REQUESTED": "fail_future", "CUSTOMER_REFUSED": "fail_refused",
            "COD_NOT_READY": "fail_cod"}


def today():
    return datetime.now(IST).date()


def phone_hash(tenant_id, phone, awb):
    """Who is opted out. OPT_OUT_SCOPE=shipment (default) matches the TMS, which opts out one shipment.
    OPT_OUT_SCOPE=phone blocks every shipment of that phone. Sandbox test NDRs all share one phone number."""
    digits = re.sub(r"\D", "", phone or "")[-10:]
    scope = f":{awb}" if os.environ.get("OPT_OUT_SCOPE", "shipment") == "shipment" else ""
    return hashlib.sha256(f"{tenant_id}:{digits}{scope}".encode()).hexdigest()[:32]


def is_opted_out(c, tenant_id, phone, awb):
    return c.execute("SELECT 1 FROM opt_outs WHERE tenant_id = %s AND phone_hash = %s",
                     (tenant_id, phone_hash(tenant_id, phone, awb))).fetchone() is not None


def get_conv(c, conv_id):
    return c.execute("SELECT * FROM conversations WHERE id = %s", (conv_id,)).fetchone()


@contextmanager
def conv_lock(c, conv_id):
    """One message at a time for each conversation. The lock ends with the connection."""
    c.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (conv_id,))
    try:
        yield
    finally:
        c.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (conv_id,))


def save(c, conv):
    c.execute("UPDATE conversations SET state = %s, owner = %s, lang = %s, slots = %s, outcome = %s, "
              "reminded_at = %s, resolved_at = %s, updated_at = now() WHERE id = %s",
              (conv["state"], conv["owner"], conv["lang"], Jsonb(conv["slots"]), conv["outcome"],
               conv["reminded_at"], conv["resolved_at"], conv["id"]))


def post(c, conv, texts, kind="reply"):
    for text in texts:
        c.execute("INSERT INTO messages (conversation_id, direction, kind, text) VALUES (%s, 'out', %s, %s)",
                  (conv["id"], kind, text))
    if texts:
        c.execute("UPDATE conversations SET last_agent_at = now() WHERE id = %s", (conv["id"],))


def say(conv, key, **params):
    return L.t(conv["lang"], key, **params)


def fmt_date(iso):
    return date.fromisoformat(iso).strftime("%a, %d %b")


def question(conv):
    s, key = conv["slots"], None
    want = s.get("want")
    if want == "reschedule":
        key = "q_day_slot" if not s.get("date") and not s.get("slot") else "q_day" if not s.get("date") else "q_slot"
    elif want == "address":
        key = "q_address" if not s.get("line1") else "q_landmark" if not s.get("landmark") else "q_pincode"
    elif conv["reason_code"] == "CUSTOMER_REFUSED":
        key = "q_refused"
    elif conv["reason_code"] == "COD_NOT_READY":
        key = "q_cod"
    return say(conv, key or "q_day_slot")


def check_pincode(tms, pin):
    """True, False, or None when the TMS cannot be asked."""
    if not re.fullmatch(r"[1-9]\d{5}", pin):
        return False
    try:
        reply = tms.pincode(pin)
    except TMSError:
        return False
    except (TMSUnavailable, OutOfBudget):
        return None
    return bool(reply.get("valid") and reply.get("serviceable"))


# ---- open ------------------------------------------------------------------------------------
def open_conversation(c, tenant_id, ndr):
    """Start the chat for one NDR. Returns (conversation, [opening texts]). No chat for a customer who said STOP."""
    data = ndr["data"]
    customer = data.get("customer") or {}
    if is_opted_out(c, tenant_id, customer.get("phone"), ndr["awb"]):
        c.execute("UPDATE ndrs SET state = 'opted_out' WHERE tenant_id = %s AND ndr_id = %s", (tenant_id, ndr["ndr_id"]))
        return None, []
    conv_id = "c_" + secrets.token_hex(12)
    reason = ndr["reason_code"]
    conv = c.execute(
        "INSERT INTO conversations (id, tenant_id, ndr_id, awb, lang, reason_code, slots, last_agent_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, now()) RETURNING *",
        (conv_id, tenant_id, ndr["ndr_id"], ndr["awb"], L.from_preferred(customer.get("preferred_language")), reason,
         Jsonb({"want": REASON_WANT.get(reason), "city": (data.get("address") or {}).get("city")}))).fetchone()
    items = data.get("items") or []
    params = {"name": (customer.get("name") or "").split(" ")[0] or "there", "brand": data.get("brand") or "your",
              "item": items[0].get("name", "order") if items else "order"}
    text = " ".join([say(conv, "hello", **params), say(conv, FAIL_KEY.get(reason, "fail_not_reachable"), **params),
                     question(conv)])
    post(c, conv, [text], kind="opening")
    c.execute("UPDATE ndrs SET state = 'contacted' WHERE tenant_id = %s AND ndr_id = %s", (tenant_id, ndr["ndr_id"]))
    add_event(c, tenant_id, ndr["ndr_id"], "conversation_opened", conversation=conv_id, lang=conv["lang"])
    return conv, [text]


def start_for_awb(c, tms, tenant_id, awb):
    """Used by the test hook. Returns (conversation, [texts]) or (None, []). Raises LookupError for an unknown AWB."""
    from .tick import ingest
    ndr = c.execute("SELECT * FROM ndrs WHERE tenant_id = %s AND awb = %s ORDER BY created_at DESC LIMIT 1",
                    (tenant_id, awb)).fetchone()
    if ndr is None:
        item = tms.find_ndr(awb)
        if item is None:
            raise LookupError(awb)
        ingest(c, tenant_id, [item])
        ndr = c.execute("SELECT * FROM ndrs WHERE tenant_id = %s AND ndr_id = %s", (tenant_id, item["ndr_id"])).fetchone()
    live = c.execute("SELECT * FROM conversations WHERE tenant_id = %s AND ndr_id = %s AND state = ANY(%s) "
                     "ORDER BY created_at DESC LIMIT 1", (tenant_id, ndr["ndr_id"], list(OPEN_STATES))).fetchone()
    if live:
        texts = [r["text"] for r in c.execute("SELECT text FROM messages WHERE conversation_id = %s AND direction = 'out' "
                                              "ORDER BY id", (live["id"],)).fetchall()]
        return live, texts
    return open_conversation(c, tenant_id, ndr)


# ---- one customer message --------------------------------------------------------------------
def handle_message(c, tms, conv_id, text):
    """Returns the agent's replies (a list of texts). Every TMS write has finished, or is saved for a retry."""
    with conv_lock(c, conv_id):
        conv = get_conv(c, conv_id)
        c.execute("INSERT INTO messages (conversation_id, direction, text) VALUES (%s, 'in', %s)", (conv_id, text))
        c.execute("UPDATE conversations SET last_customer_at = now() WHERE id = %s", (conv_id,))
        silent = conv["owner"] == "human" or conv["state"] in SILENT_STATES
        if silent and (conv["state"] == "opted_out" or not understand.is_stop(text)):
            return []                          # STOP opts out even in a closed or human-owned chat
        detected = L.detect(text)
        if detected:
            conv["lang"] = detected
        replies = step(c, tms, conv, text)
        save(c, conv)
        post(c, conv, replies)
        return replies


def step(c, tms, conv, text):
    s = conv["slots"]
    if understand.is_stop(text):
        return opt_out(c, tms, conv)
    if conv["state"] == "writing":
        return [say(conv, "write_pending")]
    if conv["state"] == "resolved":
        if s.get("done_replied"):
            return []
        s["done_replied"] = True
        return [say(conv, "already_done")]
    r = understand.read(text, {"want": s.get("want")})
    intent = r["intent"]
    # A day or address in a message about something else ("score today?") is not an answer.
    changed, problem = apply_info(conv, r) if intent in INFO_INTENTS else (False, None)

    if conv["state"] == "confirming":
        if intent == "confirm_yes" and not changed:
            return execute(c, tms, conv)
        if changed or problem:
            s.pop("pending", None)
            conv["state"] = "collecting"
            return advance(c, tms, conv, problem)
        if intent == "deny_no":
            return reject_pending(conv)

    s["unclear"] = s.get("unclear", 0)
    if intent == "abuse_or_complaint":
        conv["state"], conv["outcome"] = "closed", "closed_abuse"
        add_event(c, conv["tenant_id"], conv["ndr_id"], "conversation_closed", reason="abuse_or_complaint")
        return [say(conv, "close_polite")]
    if intent == "off_topic":
        s["offtopic"] = s.get("offtopic", 0) + 1
        if s["offtopic"] >= 3:
            return hand_off(c, conv, "off_topic")
        return [say(conv, "redirect") + " " + question(conv)]
    if intent == "discount_or_refund":
        return [say(conv, "no_promise") + " " + question(conv)]
    if intent == "cancel_order":
        s["want"] = "rto"
        return advance(c, tms, conv)
    if intent == "pay_online":
        s["want"] = "prepaid"
        return advance(c, tms, conv)
    if intent == "reschedule":
        s["want"] = "reschedule"
        return advance(c, tms, conv, problem)
    if intent == "change_address":
        s["want"] = "address"
        return advance(c, tms, conv, problem)
    if intent == "deny_no" and conv["reason_code"] == "CUSTOMER_REFUSED" and not s.get("want"):
        s["want"] = "rto"                      # "Do you still want it?" "No."
        return advance(c, tms, conv)
    if intent == "confirm_yes" and conv["reason_code"] == "CUSTOMER_REFUSED" and not s.get("want"):
        s["want"] = "reschedule"               # "Do you still want it?" "Yes." Now ask for the day.
        return advance(c, tms, conv)
    s["unclear"] += 1
    if s["unclear"] >= 2:
        return hand_off(c, conv, "not_understood")
    return [say(conv, "unclear") + " " + question(conv)]


def apply_info(conv, r):
    """Merge what the message said into the conversation. Returns (changed, problem)."""
    s, changed, problem = conv["slots"], False, None
    if r["day"] not in (None, "not_said"):
        n = understand.days_ahead(r["day"], today())
        d = None if n is None else today() + timedelta(days=n)
        if d is None or d.weekday() == 6:
            problem = "bad_day"
        elif s.get("date") != d.isoformat():
            s["date"], changed = d.isoformat(), True
    if r["slot"] not in (None, "not_said") and s.get("slot") != r["slot"]:
        s["slot"], changed = r["slot"], True
    addr = r["address"]
    for key in ("line1", "landmark"):
        if addr.get(key) and s.get(key) != addr[key]:
            s[key], changed = addr[key], True
    if addr.get("pincode") and s.get("pincode") != addr["pincode"]:
        s["pincode"], changed = addr["pincode"], True
        s.pop("pincode_ok", None)
    if changed or problem:
        s["unclear"] = 0
    return changed, problem


def advance(c, tms, conv, problem=None):
    """Work out the next step from what we know."""
    s, want = conv["slots"], conv["slots"].get("want")
    if want == "reschedule":
        if problem == "bad_day":
            return [say(conv, "bad_day")]
        if s.get("date") and s.get("slot"):
            return confirm(conv, "reattempt", {"date": s["date"], "slot": s["slot"], "note": "Set by the customer in chat"},
                           "confirm_reattempt", date=fmt_date(s["date"]), slot=L.SLOT_NAMES[conv["lang"]][s["slot"]])
        return [question(conv)]
    if want == "address":
        if s.get("pincode") and not s.get("pincode_ok"):
            ok = check_pincode(tms, s["pincode"])
            if ok is None:
                return hand_off(c, conv, "pincode_check_failed")
            if not ok:
                bad = s.pop("pincode")
                return [say(conv, "bad_pincode", pincode=bad)]
            s["pincode_ok"] = True
        if s.get("line1") and s.get("landmark") and s.get("pincode"):
            return confirm(conv, "address", {"line1": s["line1"], "landmark": s["landmark"],
                                             "city": s.get("city"), "pincode": s["pincode"]},
                           "confirm_address", line1=s["line1"], landmark=s["landmark"], pincode=s["pincode"])
        return [question(conv)]
    if want == "prepaid":
        return confirm(conv, "prepaid", {"mode": "prepaid"}, "confirm_prepaid")
    if want == "rto":
        return confirm(conv, "rto", {"reason": "Customer does not want the order"}, "confirm_rto")
    return [question(conv)]


def confirm(conv, action, body, key, **params):
    conv["slots"]["pending"] = {"action": action, "body": body}
    conv["state"] = "confirming"
    return [say(conv, key, **params)]


def reject_pending(conv):
    """The customer said NO to the summary. Forget the answer and ask again."""
    s = conv["slots"]
    action = s.pop("pending", {}).get("action")
    conv["state"] = "collecting"
    if action == "reattempt":
        s.pop("date", None), s.pop("slot", None)
    elif action == "address":
        for key in ("line1", "landmark", "pincode", "pincode_ok"):
            s.pop(key, None)
    else:
        s["want"] = None
    return [question(conv)]


def execute(c, tms, conv):
    """The customer said YES. Write to the TMS through the outbox."""
    s = conv["slots"]
    pending = s.pop("pending")
    row = outbox.submit(c, tms, conv["tenant_id"], conv["ndr_id"], conv["awb"], pending["action"], pending["body"])
    s["outbox_id"] = row["id"]
    if row["status"] == "pending":
        conv["state"] = "writing"
        return [say(conv, "write_pending")]
    return after_write(c, conv, row)


def after_write(c, conv, row):
    """Turn a finished outbox row into the next reply and the new state."""
    s = conv["slots"]
    if row["status"] == "done":
        conv["state"], conv["outcome"], conv["resolved_at"] = "resolved", row["action"], datetime.now(timezone.utc)
        c.execute("UPDATE ndrs SET state = 'resolved' WHERE tenant_id = %s AND ndr_id = %s",
                  (conv["tenant_id"], conv["ndr_id"]))
        if row["action"] == "reattempt":
            return [say(conv, "done_reattempt", date=fmt_date(row["body"]["date"]),
                        slot=L.SLOT_NAMES[conv["lang"]][row["body"]["slot"]])]
        if row["action"] == "address":
            return [say(conv, "done_address", line1=row["body"]["line1"], landmark=row["body"]["landmark"],
                        pincode=row["body"]["pincode"])]
        if row["action"] == "prepaid":
            link = find_key(row["reply"], "payment_link")
            return [say(conv, "done_prepaid", link=link) if link else say(conv, "done_prepaid_nolink")]
        return [say(conv, "done_rto")]
    code = row["error"]                      # failed
    conv["state"] = "collecting"
    if code == "BAD_DATE":
        s.pop("date", None)
        return [say(conv, "bad_day")]
    if code == "BAD_SLOT":
        s.pop("slot", None)
        return [question(conv)]
    if code == "NOT_SERVICEABLE":
        bad = s.pop("pincode", "")
        s.pop("pincode_ok", None)
        return [say(conv, "bad_pincode", pincode=bad)]
    if code == "OPTED_OUT":
        record_opt_out(c, conv)
        return []
    conv["state"], conv["outcome"] = "handoff", "write_failed"
    return [say(conv, "write_failed")]


def find_key(obj, name):
    if isinstance(obj, dict):
        if isinstance(obj.get(name), str):
            return obj[name]
        for v in obj.values():
            if (r := find_key(v, name)):
                return r
    return None


def hand_off(c, conv, reason):
    conv["state"], conv["outcome"] = "handoff", reason
    add_event(c, conv["tenant_id"], conv["ndr_id"], "handoff", reason=reason)
    return [say(conv, "handoff")]


def record_opt_out(c, conv):
    """Remember locally that this customer must never be messaged again."""
    ndr = c.execute("SELECT data FROM ndrs WHERE tenant_id = %s AND ndr_id = %s", (conv["tenant_id"], conv["ndr_id"])).fetchone()
    phone = ((ndr or {}).get("data") or {}).get("customer", {}).get("phone")
    c.execute("INSERT INTO opt_outs (tenant_id, phone_hash) VALUES (%s, %s) ON CONFLICT DO NOTHING",
              (conv["tenant_id"], phone_hash(conv["tenant_id"], phone, conv["awb"])))
    conv["state"], conv["outcome"] = "opted_out", "opted_out"
    add_event(c, conv["tenant_id"], conv["ndr_id"], "opted_out")


def opt_out(c, tms, conv):
    record_opt_out(c, conv)
    conv["slots"].pop("pending", None)
    outbox.submit(c, tms, conv["tenant_id"], conv["ndr_id"], conv["awb"], "opt_out", {})  # a retry finishes it if needed
    return [say(conv, "optout")]


# ---- background work, called by the tick -----------------------------------------------------
def contact_new(c, limit=200):
    """Open a chat for every new NDR of a polled tenant."""
    if os.environ.get("AUTO_CONTACT", "1") == "0":
        return 0
    rows = c.execute("SELECT n.* FROM ndrs n JOIN tenants t ON t.id = n.tenant_id "
                     "WHERE t.poll AND n.state = 'new' ORDER BY n.created_at LIMIT %s", (limit,)).fetchall()
    for ndr in rows:
        open_conversation(c, ndr["tenant_id"], ndr)
    return len(rows)


def finalize_writing(c):
    """Conversations that waited for a slow TMS write: send the result."""
    done = 0
    for conv in c.execute("SELECT * FROM conversations WHERE state = 'writing' AND owner = 'agent'").fetchall():
        row = c.execute("SELECT * FROM outbox WHERE id = %s", ((conv["slots"] or {}).get("outbox_id"),)).fetchone()
        if row is None or row["status"] == "pending":
            continue
        with conv_lock(c, conv["id"]):
            conv = get_conv(c, conv["id"])
            if conv["state"] != "writing":
                continue
            replies = after_write(c, conv, row)
            save(c, conv)
            post(c, conv, replies)
            done += 1
    return done


def remind(c, remind_after=None, give_up_after=None):
    """One reminder when the customer is silent. After that, the ops team gets the conversation."""
    remind_after = remind_after or int(os.environ.get("REMIND_MINUTES", "30"))
    give_up_after = give_up_after or int(os.environ.get("HANDOFF_MINUTES", "120"))
    sent = 0
    for conv in c.execute("SELECT * FROM conversations WHERE state IN ('collecting', 'confirming') AND owner = 'agent' "
                          "AND reminded_at IS NULL AND last_agent_at < now() - make_interval(mins => %s) "
                          "AND (last_customer_at IS NULL OR last_customer_at < last_agent_at)", (remind_after,)).fetchall():
        with conv_lock(c, conv["id"]):
            conv = get_conv(c, conv["id"])
            if conv["state"] not in ("collecting", "confirming") or conv["reminded_at"]:
                continue
            post(c, conv, [say(conv, "reminder") + " " + question(conv)], kind="reminder")
            c.execute("UPDATE conversations SET reminded_at = now() WHERE id = %s", (conv["id"],))
            sent += 1
    for conv in c.execute("SELECT * FROM conversations WHERE state IN ('collecting', 'confirming') AND owner = 'agent' "
                          "AND reminded_at < now() - make_interval(mins => %s) "
                          "AND (last_customer_at IS NULL OR last_customer_at < reminded_at)", (give_up_after,)).fetchall():
        c.execute("UPDATE conversations SET state = 'handoff', outcome = 'no_response', updated_at = now() WHERE id = %s",
                  (conv["id"],))
        add_event(c, conv["tenant_id"], conv["ndr_id"], "handoff", reason="no_response")
    return sent
