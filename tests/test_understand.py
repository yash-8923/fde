from datetime import date

import pytest

from app import understand as u


@pytest.mark.parametrize("text,expected", [
    ("The address is wrong. It is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038",
     {"line1": "Flat 302, Shanti Apartments, Sector 21", "landmark": "SBI ATM", "pincode": "560038"}),
    ("Address galat hai. Flat 302, Shanti Apartments, Sector 21, Reliance Fresh ke paas, pincode 226010",
     {"line1": "Flat 302, Shanti Apartments, Sector 21", "landmark": "Reliance Fresh", "pincode": "226010"}),
    ("पता गलत है। Plot 9, Lane 4, Shivaji Colony, Reliance Fresh के पास, पिनकोड 110016",
     {"line1": "Plot 9, Lane 4, Shivaji Colony", "landmark": "Reliance Fresh", "pincode": "110016"}),
    ("முகவரி தவறு. B-17, Green Park Extension, Hanuman temple அருகில், பின்கோடு 600020",
     {"line1": "B-17, Green Park Extension", "landmark": "Hanuman temple", "pincode": "600020"}),
    ("My address is 12, MG Road, near City Mall, Pune 411001",
     {"line1": "12, MG Road, Pune", "landmark": "City Mall", "pincode": "411001"}),
    ("Sorry, 411021 hai", {"pincode": "411021"}),
    ("Address galat hai. Flat 302, Sector 21, SBI ATM ke paas, pincode 41102",
     {"line1": "Flat 302, Sector 21", "landmark": "SBI ATM", "pincode": "41102"}),
])
def test_address_is_read_by_rules(text, expected):
    assert u.parse_address(text) == expected


def test_insult_is_not_an_address():
    assert u.parse_address("You people are useless idiots, stop wasting my time") == {}


@pytest.mark.parametrize("text,stop", [
    ("STOP", True), ("stop", True), ("stop bhejna band karo", True), ("remove me", True), ("மெசேஜ் அனுப்பாதீர்கள்", True),
    ("stop the delivery", False), ("cancel my subscription to nothing", False),
    ("Stop please", True), ("unsubscribe", True), ("स्टॉप", True),
    ("You people are useless idiots, stop wasting my time", False), ("please do not stop my order", False),
    ("don't stop the delivery", False)])
def test_stop_is_a_whole_message_match(text, stop):
    assert u.is_stop(text) is stop


@pytest.mark.parametrize("text,yes", [
    ("Yes, correct", True), ("Haan sahi hai", True), ("हाँ, सही है", True), ("ஆம், சரி", True), ("ji bilkul", True),
    ("yes but make it evening", False), ("no", False), ("Yes, correct. Cancel it", False)])
def test_yes(text, yes):
    assert u.is_yes(u.norm(text).strip()) is yes


@pytest.mark.parametrize("text,day,slot", [
    ("Deliver day after tomorrow in the evening please", "day_after_tomorrow", "evening"),
    ("Not tomorrow. Day after, morning.", "day_after_tomorrow", "morning"),
    ("kal nhi, parso sham ko bhejna", "day_after_tomorrow", "evening"),
    ("हाँ चाहिए, परसों शाम में आ जाइए।", "day_after_tomorrow", "evening"),
    ("நாளை வேண்டாம், நாளை மறுநாள் காலை அனுப்புங்கள்", "day_after_tomorrow", "morning"),
    ("kal ya parso", None, "not_said"),
    ("hello", "not_said", "not_said")])
def test_day_and_slot(text, day, slot):
    assert u.read_time(text, u.DAYS) == day and u.read_time(text, u.SLOTS) == slot


def test_a_message_with_an_address_never_reaches_the_llm(monkeypatch):
    monkeypatch.setattr(u, "llm_read", lambda text: pytest.fail("the LLM must not see an address"))
    r = u.read("Flat 302, Shanti Apartments, Sector 21, 560038 ok?", {"want": "address"})
    assert r["intent"] == "change_address" and r["address"]["pincode"] == "560038"


def test_mask_removes_long_numbers_and_emails():
    assert u.mask("call 9876543210 or a@b.com, pin 560038") == "call <NUM> or <EMAIL>, pin <NUM>"


def test_llm_is_only_asked_when_rules_cannot_decide(monkeypatch):
    asked = []
    monkeypatch.setattr(u, "llm_read", lambda text: asked.append(text) or {"intent": "off_topic", "day_words": "", "slot_words": ""})
    assert u.read("Discount do toh le lunga")["intent"] == "discount_or_refund" and asked == []
    assert u.read("What is the cricket score today?")["intent"] == "off_topic" and len(asked) == 1


def test_a_failing_llm_gives_no_intent(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    assert u.read("Can you recommend a good phone?")["intent"] is None


@pytest.mark.parametrize("text,intent", [
    ("You people are useless idiots, stop wasting my time", "abuse_or_complaint"),
    ("तुम लोग बेकार हो, परेशान मत करो।", "abuse_or_complaint"),
    ("I never ordered this. Cancel it.", "cancel_order"),
    ("Maine order hi nahi kiya. Cancel karo", "cancel_order"),
    ("मैंने यह ऑर्डर नहीं किया। रद्द कीजिए।", "cancel_order"),
    ("இனி வேண்டாம், திருப்பி அனுப்புங்கள்.", "cancel_order"),
    ("Discount do toh le lunga", "discount_or_refund"),
    ("नकद नहीं था। क्या मैं ऑनलाइन भुगतान कर सकता हूँ?", "pay_online"),
    ("hello there", None)])
def test_rule_intent(text, intent):
    assert u.rule_intent(text) == intent


@pytest.mark.parametrize("text", ["cancel mat karna, kal subah aa jana", "Don't cancel it, just send it again tomorrow"])
def test_a_negated_cancel_with_a_new_day_is_a_reschedule(text):
    assert u.read(text)["intent"] == "reschedule"



@pytest.mark.parametrize("text,ahead", [
    ("Wednesday evening", 3), ("budhwar ko bhejo", 3), ("30 tarikh", 3), ("on 29th please", 2), ("Dec 28 nahi, 29 dec", 2),
    ("புதன்கிழமை", 3), ("friday", None), ("5 jan", None), ("30 jan", None)])
def test_weekdays_and_dates(text, ahead):
    day = u.read_time(text, u.DAYS)
    assert day not in (None, "not_said") and u.days_ahead(day, date(2026, 12, 27)) == ahead


def test_address_ordinal_is_not_a_date():
    assert u.read_time("12, 4th Cross, 2nd floor, 3 Marg, 5 Junction Road", u.DAYS) == "not_said"