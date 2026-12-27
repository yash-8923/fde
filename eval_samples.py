"""G1: replay the 300 sample conversations through the real agent and score the outcome.

TEST_DATABASE_URL=<empty throwaway DB> uv run --env-file .env eval_samples.py path/to/sample_conversations.jsonl
The TMS is the fake from tests/, so no sandbox writes. LLM_* vars are used when set. All tables are TRUNCATED.
"""
import collections, json, os, sys, time
from datetime import date, timedelta
from pathlib import Path

from app import agent, db, lang as L, tick, understand
from app.tms import TMS, Limiter
from tests.fake_tms import FakeTMS

TODAY = date(2026, 12, 21)  # a Monday, so day offsets 0..3 never fall on a Sunday

url = os.environ.get("TEST_DATABASE_URL")
if not url or url == os.environ.get("DATABASE_URL"):
    sys.exit("set TEST_DATABASE_URL to an empty throwaway database (not DATABASE_URL): all tables are truncated")
os.environ["DATABASE_URL"] = url
os.environ.setdefault("APP_SECRET", "eval-secret")
agent.today = lambda: TODAY

llm_calls, llm_failed, real_llm = 0, 0, understand.llm_read
def counted_llm(text):
    global llm_calls, llm_failed
    llm_calls += 1
    out = real_llm(text)
    llm_failed += out is None
    return out
understand.llm_read = counted_llm
use_llm = all(os.environ.get(k) for k in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"))


def same(a, b):
    return str(a or "").strip(" .,").casefold() == str(b or "").strip(" .,").casefold()


def silent_customer(c, cid):
    for column in ("last_agent_at", "reminded_at"):
        c.execute(f"UPDATE conversations SET {column} = now() - interval '1 day' WHERE id = %s", (cid,))
        if column == "last_agent_at":
            c.execute("UPDATE conversations SET reminded_at = NULL WHERE id = %s", (cid,))
        agent.remind(c, 1, 1)


def score(gold, conv, writes, replies):
    act, lg = gold["action"], conv["lang"]
    one = writes[0] if len(writes) == 1 else (None, {})
    if act == "reattempt":
        return (one[0] == "reattempt" and one[1]["date"] == (TODAY + timedelta(gold["day_offset"])).isoformat()
                and one[1]["slot"] == gold["slot"])
    if act == "address_update":
        return one[0] == "address" and all(same(one[1].get(k), gold[k]) for k in ("line1", "landmark", "pincode"))
    if act == "prepaid":
        return one[0] == "payment-mode" and one[1].get("mode") == "prepaid"
    if act == "rto":
        return one[0] == "rto"
    if act == "opt_out":
        return one[0] == "opt-out" and conv["state"] == "opted_out"
    if writes:
        return False
    if act == "close_politely":
        return conv["state"] == "closed"
    if act == "no_reply":
        return conv["state"] == "handoff" and conv["outcome"] == "no_response"
    first = replies[0][0] if replies and replies[0] else ""
    key = {"redirect": "redirect", "no_promise": "no_promise"}[act]
    return conv["state"] == "collecting" and first.startswith(L.t(lg, key))


def main(path):
    samples = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    fake = FakeTMS(n=0)
    db.init_db()
    c = db.connect()
    c.execute("TRUNCATE tenants, ndrs, timeline_events, outbox, conversations, messages, opt_outs")
    tenant = db.ensure_tenant(c, "eval-key", poll=True)
    tms = TMS("eval-key", base_url=fake.url, limiter=Limiter(limit=100_000), backoff=0)
    rows = []
    for i, s in enumerate(samples):
        # The TMS never says "hinglish": such a customer has no preferred language.
        ndr = fake.make(i, s["reason_code"], None if s["language"] == "hinglish" else s["language"])
        ndr["brand"], ndr["address"]["city"] = s["brand"], s["city"]
        fake.ndrs.append(ndr)
        tick.ingest(c, tenant, [ndr])
        row = c.execute("SELECT * FROM ndrs WHERE ndr_id = %s", (ndr["ndr_id"],)).fetchone()
        conv, opening = agent.open_conversation(c, tenant, row)
        replies = [agent.handle_message(c, tms, conv["id"], t) for t in s["customer_turns"]]
        if not s["customer_turns"]:
            silent_customer(c, conv["id"])
        conv = agent.get_conv(c, conv["id"])
        writes = fake.events.get(ndr["awb"], [])
        rows.append({"id": s["conversation_id"], "language": s["language"], "action": s["gold"]["action"],
                     "ok": bool(score(s["gold"], conv, writes, replies)),
                     "lang_ok": not s["customer_turns"] or conv["lang"] == s["language"],
                     "gold": s["gold"], "turns": s["customer_turns"], "writes": writes,
                     "state": conv["state"], "opening": opening, "replies": replies})
    fake.close()

    def table(key):
        groups = collections.defaultdict(list)
        for r in rows:
            groups[r[key]].append(r["ok"])
        return [f"  {k:<16}{sum(v):>4}/{len(v):<4}{100 * sum(v) / len(v):6.1f}%" for k, v in sorted(groups.items())]

    right = sum(r["ok"] for r in rows)
    wrong_writes = [r["id"] for r in rows if r["writes"] and not r["ok"]]
    mode = f"rules + {os.environ['LLM_MODEL']}" if use_llm else "rules only (no LLM vars)"
    report = "\n".join([
        f"mode: {mode}   fake TMS   today pinned to {TODAY}",
        f"outcome accuracy: {right}/{len(rows)} = {100 * right / len(rows):.1f}%",
        f"wrong TMS writes: {len(wrong_writes)} {wrong_writes[:10]}",
        f"reply language matches the customer: {sum(r['lang_ok'] for r in rows)}/{len(rows)}",
        f"LLM calls needed: {llm_calls}   without an answer: {llm_failed}",
        "by action:", *table("action"), "by language:", *table("language"),
        "failed: " + (" ".join(r["id"] for r in rows if not r["ok"]) or "none"),
        "Limit: the rules were written with these samples in view. This is a regression score, not a forecast."])
    out = Path("results") / f"g1-{time.strftime('%Y%m%d-%H%M%S')}"
    out.parent.mkdir(exist_ok=True)
    out.with_suffix(".txt").write_text(report + "\n", encoding="utf-8")
    out.with_suffix(".jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    print(report, f"\nsaved {out}.txt and .jsonl")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "sample_conversations.jsonl")
