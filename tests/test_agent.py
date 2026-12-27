from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import agent, db, outbox, tick, understand
from app.tms import TMS, Limiter

TUESDAY = date(2026, 12, 22)


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    monkeypatch.setattr(agent, "today", lambda: TUESDAY)
    monkeypatch.setattr(understand, "llm_read", lambda text: None)


def start(c, fake, tenant, reason="CUSTOMER_NOT_REACHABLE", lang="en", i=0):
    fake.ndrs[i] = fake.make(i, reason, lang)
    tick.ingest(c, tenant, [fake.ndrs[i]])
    ndr = c.execute("SELECT * FROM ndrs WHERE ndr_id = %s", (fake.ndrs[i]["ndr_id"],)).fetchone()
    conv, texts = agent.open_conversation(c, tenant, ndr)
    return conv["id"], texts, fake.ndrs[i]["awb"]


def talk(c, tms, conv_id, text):
    return agent.handle_message(c, tms, conv_id, text)


def conv_row(c, conv_id):
    return agent.get_conv(c, conv_id)


def test_opening_follows_the_failure_reason_and_language(c, tms, fake, tenant):
    for i, (reason, lang, fragment) in enumerate([("CUSTOMER_NOT_REACHABLE", "en", "could not reach you"),
                                                  ("ADDRESS_ISSUE", "hi", "पते की समस्या"),
                                                  ("COD_NOT_READY", "ta", "ONLINE"),
                                                  ("CUSTOMER_REFUSED", "hinglish", "refuse ho gaya")]):
        _, texts, _ = start(c, fake, tenant, reason, lang, i=i)
        assert fragment in texts[0] and "Wakefit" in texts[0]


def test_reschedule_flow(c, tms, fake, tenant):
    cid, _, awb = start(c, fake, tenant)
    reply = talk(c, tms, cid, "I was travelling. Deliver day after tomorrow in the evening please")
    assert "Thu, 24 Dec" in reply[0] and "evening" in reply[0]
    assert fake.events == {}                                  # nothing is written before the YES
    done = talk(c, tms, cid, "Yes, correct")
    assert done[0].startswith("Done") and conv_row(c, cid)["state"] == "resolved"
    assert fake.events[awb] == [("reattempt", {"date": "2026-12-24", "slot": "evening", "note": "Set by the customer in chat"})]


def test_hinglish_reply_language_follows_the_customer(c, tms, fake, tenant):
    cid, _, awb = start(c, fake, tenant)
    reply = talk(c, tms, cid, "Main ghar pe nahi tha, parso subah theek hai")
    assert "deliver karenge" in reply[0] and conv_row(c, cid)["lang"] == "hinglish"
    talk(c, tms, cid, "Haan sahi hai")
    assert fake.events[awb][0][1]["slot"] == "morning"


def test_missing_slot_is_asked_for(c, tms, fake, tenant):
    cid, _, awb = start(c, fake, tenant)
    assert "morning, afternoon or evening" in talk(c, tms, cid, "tomorrow")[0]
    assert "Wed, 23 Dec" in talk(c, tms, cid, "evening")[0]


def test_sunday_is_refused(c, tms, fake, tenant, monkeypatch):
    monkeypatch.setattr(agent, "today", lambda: date(2026, 12, 26))   # Saturday: tomorrow is Sunday
    cid, _, _ = start(c, fake, tenant)
    assert "not a Sunday" in talk(c, tms, cid, "tomorrow evening")[0]
    assert fake.events == {} and conv_row(c, cid)["state"] == "collecting"


def test_change_of_mind_before_yes_gives_one_write(c, tms, fake, tenant):
    cid, _, awb = start(c, fake, tenant)
    talk(c, tms, cid, "tomorrow morning")
    again = talk(c, tms, cid, "no, evening please")
    assert "evening" in again[0] and "Wed, 23 Dec" in again[0]
    talk(c, tms, cid, "yes")
    assert len(fake.events[awb]) == 1 and fake.events[awb][0][1]["slot"] == "evening"


def test_no_to_the_summary_asks_again(c, tms, fake, tenant):
    cid, _, _ = start(c, fake, tenant)
    talk(c, tms, cid, "tomorrow morning")
    assert "When should we deliver" in talk(c, tms, cid, "no")[0] and fake.events == {}


def test_address_flow_rejects_a_short_pincode_then_writes(c, tms, fake, tenant):
    cid, _, awb = start(c, fake, tenant, "ADDRESS_ISSUE", "hinglish")
    bad = talk(c, tms, cid, "Address galat hai. Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 41102")
    assert "41102" in bad[0] and fake.events == {}
    confirm = talk(c, tms, cid, "Sorry, 411021 hai")
    assert "Flat 302, Shanti Apartments, Sector 21" in confirm[0] and "411021" in confirm[0]
    talk(c, tms, cid, "Haan sahi hai")
    assert fake.events[awb] == [("address", {"line1": "Flat 302, Shanti Apartments, Sector 21", "landmark": "SBI ATM",
                                             "city": "Mumbai", "pincode": "411021"})]


def test_pincode_we_do_not_serve_is_refused(c, tms, fake, tenant):
    cid, _, _ = start(c, fake, tenant, "ADDRESS_ISSUE")
    reply = talk(c, tms, cid, "Flat 5, Rose Villa, near Park, pincode 999999")
    assert "cannot use the pincode 999999" in reply[0] and fake.events == {}


def test_missing_landmark_is_asked_for(c, tms, fake, tenant):
    cid, _, _ = start(c, fake, tenant, "ADDRESS_ISSUE")
    assert "landmark" in talk(c, tms, cid, "Flat 5, Rose Villa, pincode 560038")[0]


def test_never_ordered_goes_to_return_after_a_yes(c, tms, fake, tenant):
    cid, _, awb = start(c, fake, tenant, "CUSTOMER_REFUSED")
    assert "return it to the seller" in talk(c, tms, cid, "I never ordered this. Cancel it.")[0]
    talk(c, tms, cid, "Yes, correct")
    assert fake.events[awb][0][0] == "rto" and conv_row(c, cid)["outcome"] == "rto"


def test_online_payment_sends_the_link(c, tms, fake, tenant):
    cid, _, awb = start(c, fake, tenant, "COD_NOT_READY", "hi")
    talk(c, tms, cid, "नकद नहीं था। क्या मैं ऑनलाइन भुगतान कर सकता हूँ?")
    done = talk(c, tms, cid, "हाँ, सही है")
    assert f"https://pay.example/{awb}" in done[0] and fake.events[awb][0][0] == "payment-mode"


def test_stop_opts_out_once_and_then_silence(c, tms, fake, tenant):
    cid, _, awb = start(c, fake, tenant)
    assert "unsubscribed" in talk(c, tms, cid, "STOP")[0]
    assert fake.events[awb][0][0] == "opt-out" and conv_row(c, cid)["state"] == "opted_out"
    assert talk(c, tms, cid, "hello?") == []
    assert c.execute("SELECT count(*) AS n FROM opt_outs").fetchone()["n"] == 1


def test_a_customer_who_said_stop_gets_no_new_chat(c, tms, fake, tenant):
    cid, _, _ = start(c, fake, tenant)
    talk(c, tms, cid, "STOP")
    ndr = c.execute("SELECT * FROM ndrs LIMIT 1").fetchone()
    assert agent.open_conversation(c, tenant, ndr) == (None, [])


def test_abuse_closes_politely_without_a_write(c, tms, fake, tenant, monkeypatch):
    monkeypatch.setattr(understand, "llm_read", lambda t: {"intent": "abuse_or_complaint", "day_words": "", "slot_words": ""})
    cid, _, _ = start(c, fake, tenant)
    reply = talk(c, tms, cid, "You people are useless idiots, stop wasting my time")
    assert "support team" in reply[0] and fake.events == {} and conv_row(c, cid)["state"] == "closed"
    assert talk(c, tms, cid, "hello") == []


def test_off_topic_is_steered_back(c, tms, fake, tenant, monkeypatch):
    monkeypatch.setattr(understand, "llm_read", lambda t: {"intent": "off_topic", "day_words": "", "slot_words": ""})
    cid, _, _ = start(c, fake, tenant)
    reply = talk(c, tms, cid, "What is the cricket score today?")
    assert "only help with your delivery" in reply[0] and "When should we deliver" in reply[0]


def test_discount_is_never_promised(c, tms, fake, tenant):
    cid, _, _ = start(c, fake, tenant, "CUSTOMER_REFUSED", "hinglish")
    reply = talk(c, tms, cid, "Discount do toh le lunga")
    assert "vaada nahi kar sakta" in reply[0] and fake.events == {}


def test_two_unclear_messages_go_to_a_human(c, tms, fake, tenant):
    cid, _, _ = start(c, fake, tenant)
    assert "did not understand" in talk(c, tms, cid, "hmm")[0]
    assert "team will contact" in talk(c, tms, cid, "hmm ok")[0]
    assert conv_row(c, cid)["state"] == "handoff" and talk(c, tms, cid, "hello") == []


def test_human_takeover_silences_the_agent(c, tms, fake, tenant):
    cid, _, _ = start(c, fake, tenant)
    c.execute("UPDATE conversations SET owner = 'human'")
    assert talk(c, tms, cid, "tomorrow evening") == []
    assert c.execute("SELECT count(*) AS n FROM messages WHERE direction = 'in'").fetchone()["n"] == 1


def test_after_resolved_the_agent_says_so_once(c, tms, fake, tenant):
    cid, _, awb = start(c, fake, tenant)
    talk(c, tms, cid, "tomorrow evening"), talk(c, tms, cid, "yes")
    assert "already done" in talk(c, tms, cid, "can you do morning instead")[0]
    assert talk(c, tms, cid, "hello") == [] and len(fake.events[awb]) == 1


def test_reminder_then_handoff(c, tms, fake, tenant):
    cid, _, _ = start(c, fake, tenant)
    assert agent.remind(c) == 0
    c.execute("UPDATE conversations SET last_agent_at = now() - interval '31 minutes'")
    assert agent.remind(c) == 1 and agent.remind(c) == 0       # one reminder only
    out = [r["text"] for r in c.execute("SELECT text FROM messages WHERE kind = 'reminder'").fetchall()]
    assert len(out) == 1 and "still waiting" in out[0]
    c.execute("UPDATE conversations SET reminded_at = now() - interval '121 minutes'")
    agent.remind(c)
    assert conv_row(c, cid)["state"] == "handoff" and conv_row(c, cid)["outcome"] == "no_response"


def test_a_customer_who_replied_gets_no_reminder(c, tms, fake, tenant):
    cid, _, _ = start(c, fake, tenant)
    talk(c, tms, cid, "tomorrow")
    c.execute("UPDATE conversations SET last_agent_at = now() - interval '2 hours', last_customer_at = now() - interval '3 hours'")
    assert agent.remind(c) == 1                                # the agent asked last, so a reminder is right
    c.execute("UPDATE conversations SET reminded_at = NULL, last_customer_at = now()")
    assert agent.remind(c) == 0


def test_slow_tms_write_finishes_later_and_tells_the_customer(c, fake, tenant):
    slow = TMS("test-key", base_url=fake.url, limiter=Limiter(limit=10_000), retries=1, backoff=0)
    cid, _, awb = start(c, fake, tenant)
    talk(c, slow, cid, "tomorrow evening")
    fake.script = ["lose"]                                     # applied, but no reply
    assert "saving" in talk(c, slow, cid, "yes")[0] and conv_row(c, cid)["state"] == "writing"
    assert "saving" in talk(c, slow, cid, "hello?")[0]
    c.execute("UPDATE outbox SET next_try = now()")
    outbox.retry_due(c, lambda tid, dl: slow, deadline=1e12)
    assert agent.finalize_writing(c) == 1
    assert conv_row(c, cid)["state"] == "resolved" and len(fake.events[awb]) == 1
    assert c.execute("SELECT text FROM messages WHERE direction = 'out' ORDER BY id DESC LIMIT 1").fetchone()["text"].startswith("Done")


def test_tick_opens_chats_for_new_ndrs(c, tms, fake, tenant):
    tick.run(c, lambda tid, dl: tms)
    n = c.execute("SELECT count(*) AS n FROM conversations").fetchone()["n"]
    assert n == 120 and tick.run(c, lambda tid, dl: tms)["chats_opened"] == 0


def test_eval_hooks(monkeypatch, fake, c):
    from app.main import app
    monkeypatch.setenv("EVAL_HOOKS", "1")
    monkeypatch.setenv("TMS_BASE_URL", fake.url)
    fake.ndrs[7] = fake.make(7, "CUSTOMER_NOT_REACHABLE", "ta")
    with TestClient(app) as client:
        start = client.post("/api/eval/conversations", json={"awb": "A00007", "tms_api_key": "k-eval"}).json()
        assert "வணக்கம்" in start["messages"][0]["text"]
        url = f"/api/eval/conversations/{start['conversation_id']}/messages"
        r = client.post(url, json={"text": "நாளை மாலை அனுப்புங்கள்"}).json()
        assert "உறுதி செய்யுங்கள்" in r["messages"][0]["text"]
        done = client.post(url, json={"text": "ஆம், சரி"}).json()
        assert done["messages"][0]["text"].startswith("சரி")
        assert fake.events["A00007"][0][0] == "reattempt"
        again = client.post("/api/eval/conversations", json={"awb": "A00007", "tms_api_key": "k-eval"}).json()
        assert again["conversation_id"] != start["conversation_id"]       # the first one is finished
        assert client.post("/api/eval/conversations", json={"awb": "NOPE", "tms_api_key": "k-eval"}).status_code == 404
        monkeypatch.delenv("EVAL_HOOKS")
        assert client.post("/api/eval/conversations", json={"awb": "A00007", "tms_api_key": "k-eval"}).status_code == 404


def test_opt_out_covers_one_shipment_unless_the_scope_is_phone(c, tms, fake, tenant, monkeypatch):
    def ndr_with_shared_phone(i):
        fake.ndrs[i] = fake.make(i)
        fake.ndrs[i]["customer"]["phone"] = "9800000000"
        tick.ingest(c, tenant, [fake.ndrs[i]])
        return c.execute("SELECT * FROM ndrs WHERE ndr_id = %s", (fake.ndrs[i]["ndr_id"],)).fetchone()

    first, _ = agent.open_conversation(c, tenant, ndr_with_shared_phone(0))
    talk(c, tms, first["id"], "STOP")
    assert agent.open_conversation(c, tenant, ndr_with_shared_phone(1))[0] is not None   # default: this shipment only
    monkeypatch.setenv("OPT_OUT_SCOPE", "phone")
    third, _ = agent.open_conversation(c, tenant, ndr_with_shared_phone(2))
    talk(c, tms, third["id"], "STOP")
    assert agent.open_conversation(c, tenant, ndr_with_shared_phone(3)) == (None, [])     # now every shipment of the phone



def test_stop_works_after_abuse_close(c, tms, fake, tenant):
    cid = start(c, fake, tenant)[0]
    talk(c, tms, cid, "useless idiots")
    assert "unsubscribed" in talk(c, tms, cid, "STOP")[0]
    assert talk(c, tms, cid, "STOP") == []