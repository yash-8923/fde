from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import agent, tick, understand

TUESDAY = date(2026, 12, 22)


@pytest.fixture(autouse=True)
def fixed(monkeypatch):
    monkeypatch.setattr(agent, "today", lambda: TUESDAY)
    monkeypatch.setattr(understand, "llm_read", lambda text: None)


@pytest.fixture
def client(monkeypatch, fake, c, tenant):
    from app.main import app
    monkeypatch.delenv("CONSOLE_PASSWORD", raising=False)      # the console is open unless a test sets a password
    monkeypatch.setenv("TMS_API_KEY", "test-key")
    monkeypatch.setenv("TMS_BASE_URL", fake.url)
    with TestClient(app) as cl:
        yield cl


@pytest.fixture
def auth(client):
    return {}                      # open console: no header needed


def new_chat(c, fake, tenant, i, reason="CUSTOMER_NOT_REACHABLE", lang="en"):
    fake.ndrs[i] = fake.make(i, reason, lang)
    tick.ingest(c, tenant, [fake.ndrs[i]])
    ndr = c.execute("SELECT * FROM ndrs WHERE ndr_id = %s", (fake.ndrs[i]["ndr_id"],)).fetchone()
    return agent.open_conversation(c, tenant, ndr)[0]["id"]


def test_chat_flow_and_incremental_reads(client, c, fake, tenant):
    cid = new_chat(c, fake, tenant, 0)
    first = client.get(f"/api/chat/{cid}/messages").json()
    assert first["conversation"]["brand"] == "Wakefit" and first["conversation"]["first_name"] == "Kavya"
    assert [m["from"] for m in first["messages"]] == ["agent"] and "phone" not in str(first)
    sent = client.post(f"/api/chat/{cid}/messages", json={"text": "tomorrow evening"}).json()
    assert [m["from"] for m in sent["messages"]] == ["customer", "agent"] and "YES" in sent["messages"][1]["text"]
    done = client.post(f"/api/chat/{cid}/messages", json={"text": "yes"}).json()
    assert done["messages"][-1]["text"].startswith("Done") and done["conversation"]["state"] == "resolved"
    last = sent["messages"][-1]["id"]
    assert [m["id"] for m in client.get(f"/api/chat/{cid}/messages?after={last}").json()["messages"]] == \
        [m["id"] for m in done["messages"]]
    assert len(fake.events["A00000"]) == 1


def test_chat_rejects_bad_input(client, c, fake, tenant):
    cid = new_chat(c, fake, tenant, 0)
    assert client.get("/api/chat/c_nope/messages").status_code == 404
    assert client.post("/api/chat/c_nope/messages", json={"text": "hi"}).status_code == 404
    assert client.post(f"/api/chat/{cid}/messages", json={"text": ""}).status_code == 422
    assert client.post(f"/api/chat/{cid}/messages", json={"text": "x" * 1001}).status_code == 422


def test_console_is_open_without_a_password(client):
    assert client.get("/api/console/auth").json() == {"login_required": False}
    assert client.get("/api/console/conversations").status_code == 200
    assert client.get("/api/console/metrics").status_code == 200
    assert client.post("/api/console/login", json={"password": "x"}).json() == {"token": None, "auth": "off"}


def test_console_needs_login_when_a_password_is_set(client, monkeypatch):
    monkeypatch.setenv("CONSOLE_PASSWORD", "pw")
    assert client.get("/api/console/auth").json() == {"login_required": True}
    assert client.get("/api/console/conversations").status_code == 401
    assert client.get("/api/console/metrics", headers={"Authorization": "Bearer 1.bad"}).status_code == 401
    assert client.get("/api/console/metrics", headers={"Authorization": "Bearer 9999999999.00"}).status_code == 401
    monkeypatch.setattr("app.api.time.sleep", lambda s: None)
    assert client.post("/api/console/login", json={"password": "wrong"}).status_code == 401
    assert client.post("/api/console/login", json={"password": "pw"}).status_code == 200
    assert client.get("/api/console/conversations").status_code == 200       # the cookie from the login works


def test_list_filters_and_masking(client, auth, c, fake, tenant):
    new_chat(c, fake, tenant, 0)
    b = new_chat(c, fake, tenant, 1, "ADDRESS_ISSUE", "hi")
    client.post(f"/api/chat/{b}/messages", json={"text": "hmm"}), client.post(f"/api/chat/{b}/messages", json={"text": "hmm"})
    everything = client.get("/api/console/conversations", headers=auth).json()
    assert everything["total"] == 2 and "9800000000" not in str(everything)
    assert all(r["phone"].startswith("******") for r in everything["conversations"])
    only = lambda **q: client.get("/api/console/conversations", params=q, headers=auth).json()
    assert only(reason="ADDRESS_ISSUE")["total"] == 1 and only(lang="en")["total"] == 1 and only(lang="hi")["total"] == 1
    assert only(state="handoff")["conversations"][0]["id"] == b and only(attention=True)["total"] == 1
    assert only(q="A00001")["total"] == 1 and only(q="nobody")["total"] == 0 and only(state="collecting,handoff")["total"] == 2
    assert only(limit=1)["total"] == 2 and len(only(limit=1)["conversations"]) == 1
    assert only(state="handoff")["conversations"][0]["last_message"].startswith("धन्यवाद")


def test_detail_has_messages_timeline_and_writes(client, auth, c, fake, tenant):
    cid = new_chat(c, fake, tenant, 0)
    client.post(f"/api/chat/{cid}/messages", json={"text": "tomorrow evening"})
    client.post(f"/api/chat/{cid}/messages", json={"text": "yes"})
    d = client.get(f"/api/console/conversations/{cid}", headers=auth).json()
    assert d["conversation"]["outcome"] == "reattempt" and d["ndr"]["customer"]["phone"].startswith("******")
    assert [w["status"] for w in d["writes"]] == ["done"] and d["writes"][0]["action"] == "reattempt"
    kinds = [t["kind"] for t in d["timeline"]]
    assert kinds[0] == "ndr_received" and "write_done" in kinds and kinds.count("conversation_opened") == 1
    assert [t["at"] for t in d["timeline"]] == sorted(t["at"] for t in d["timeline"])
    by_awb = client.get("/api/console/shipments/A00000/timeline", headers=auth).json()
    assert len(by_awb["timeline"]) == len(d["timeline"]) and client.get("/api/console/shipments/NOPE/timeline", headers=auth).status_code == 404


def test_takeover_silences_agent_and_release_resumes(client, auth, c, fake, tenant):
    cid = new_chat(c, fake, tenant, 0)
    url = f"/api/console/conversations/{cid}"
    assert client.post(f"{url}/messages", json={"text": "hello"}, headers=auth).status_code == 409   # take over first
    assert client.post(f"{url}/takeover", headers=auth).json()["owner"] == "human"
    quiet = client.post(f"/api/chat/{cid}/messages", json={"text": "tomorrow evening"}).json()
    assert [m["from"] for m in quiet["messages"]] == ["customer"]                       # stored, no agent reply
    assert client.post(f"{url}/messages", json={"text": "Hi, this is Ravi from Dellivery"}, headers=auth).status_code == 200
    seen = client.get(f"/api/chat/{cid}/messages").json()["messages"]
    assert seen[-1]["from"] == "human" and seen[-1]["text"].startswith("Hi, this is Ravi")
    assert client.post(f"{url}/release", headers=auth).json()["owner"] == "agent"
    back = client.post(f"/api/chat/{cid}/messages", json={"text": "tomorrow evening"}).json()
    assert back["messages"][-1]["from"] == "agent"
    kinds = [t["kind"] for t in client.get(url, headers=auth).json()["timeline"] if t["type"] == "event"]
    assert {"human_takeover", "human_message", "human_release"} <= set(kinds)


def test_release_after_handoff_and_close(client, auth, c, fake, tenant):
    cid = new_chat(c, fake, tenant, 0)
    client.post(f"/api/chat/{cid}/messages", json={"text": "hmm"}), client.post(f"/api/chat/{cid}/messages", json={"text": "hmm ok"})
    url = f"/api/console/conversations/{cid}"
    assert client.post(f"{url}/takeover", headers=auth).status_code == 200
    assert client.post(f"{url}/release", headers=auth).json()["state"] == "collecting"
    assert client.post(f"{url}/close", headers=auth).json()["state"] == "closed"
    assert client.get(url, headers=auth).json()["conversation"]["outcome"] == "closed_by_human"
    assert client.post("/api/console/conversations/c_nope/takeover", headers=auth).status_code == 404


def test_metrics_and_scope(client, auth, c, fake, tenant):
    from app import db
    a, b, d = (new_chat(c, fake, tenant, i, r) for i, r in
               ((0, "CUSTOMER_NOT_REACHABLE"), (1, "CUSTOMER_NOT_REACHABLE"), (2, "CUSTOMER_REFUSED")))
    for text in ("tomorrow evening", "yes"):
        client.post(f"/api/chat/{a}/messages", json={"text": text})
    client.post(f"/api/chat/{b}/messages", json={"text": "STOP"})
    client.post(f"/api/chat/{d}/messages", json={"text": "I never ordered this. Cancel it."})
    client.post(f"/api/chat/{d}/messages", json={"text": "yes"})
    other = db.ensure_tenant(c, "grader-key")                                 # a test tenant: not polled
    fake.ndrs[5] = fake.make(5)
    tick.ingest(c, other, [fake.ndrs[5]])
    agent.open_conversation(c, other, c.execute("SELECT * FROM ndrs WHERE tenant_id = %s", (other,)).fetchone())
    m = client.get("/api/console/metrics", headers=auth).json()
    assert (m["contacted"], m["responded"], m["resolved"], m["rescued"], m["returned"], m["opted_out"]) == (3, 3, 2, 1, 1, 1)
    assert m["rescued_pct"] == 33.3 and m["response_pct"] == 100.0 and m["open"] == 0
    assert m["time_to_resolve_minutes"]["median"] is not None and m["tms_writes"] == {"done": 3}
    assert {r["key"]: r["rescued"] for r in m["by_reason"]} == {"CUSTOMER_NOT_REACHABLE": 1, "CUSTOMER_REFUSED": 0}
    assert client.get("/api/console/metrics?scope=all", headers=auth).json()["contacted"] == 4
    assert client.get("/api/console/metrics?hours=0", headers=auth).json()["rescued_pct"] is None
    assert "definitions" in m
