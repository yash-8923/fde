"""Check the deployed test hooks against the real TMS sandbox, one scenario for each outcome.

    uv run checks/check_hooks.py                  # all scenarios, about 4 minutes
    uv run checks/check_hooks.py --only address   # one scenario (reschedule, address, prepaid, rto, stop, abuse, llm)

Reads TMS_API_KEY from your .env by itself. Needs EVAL_HOOKS=1 on the service.
Each scenario makes its own test NDR, talks through the hooks, then reads the TMS.
Optional in .env: HOOK_URL (default https://fde-22cl.onrender.com), TMS_BASE_URL.
Results are saved in checks/results/. The key is never printed or saved.
Not covered: a write whose reply is lost (the real TMS cannot be made to do that).
"""
import argparse, json, os, sys, time, urllib.error, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = []


def load_env():
    for path in (HERE.parent / ".env", HERE / ".env", Path.cwd() / ".env"):
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def call(method, url, body=None, key=None, timeout=120):
    headers = {"Content-Type": "application/json", "User-Agent": "hook-check/0.2"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, method=method, headers=headers,
                                 data=None if body is None else json.dumps(body).encode())
    for attempt in range(4):          # the TMS fails about 1 read in 15, and a sleeping service needs a moment
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read().decode() or "null")
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors="replace")
            if e.code < 500 and e.code != 429:
                try:
                    return e.code, json.loads(text)
                except json.JSONDecodeError:
                    return e.code, text
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        time.sleep(3 * (attempt + 1))
    return 0, "no reply after 4 tries"


def flat(x):
    return json.dumps(x, ensure_ascii=False).lower().replace("-", "").replace("_", "")


class Env:
    def __init__(self):
        load_env()
        self.key = os.environ.get("TMS_API_KEY") or sys.exit("TMS_API_KEY not found. Put it in .env in the project folder.")
        self.hook = os.environ.get("HOOK_URL", "https://fde-22cl.onrender.com").rstrip("/")
        self.tms = os.environ.get("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")

    def new_ndr(self, reason, lang="en"):
        status, new = call("POST", f"{self.tms}/v1/sandbox/ndr", {"reason_code": reason, "language": lang,
                                                                  "customer_name": "Hook Check"}, key=self.key)
        return new.get("awb") if isinstance(new, dict) else None

    def start(self, awb):
        status, r = call("POST", f"{self.hook}/api/eval/conversations", {"awb": awb, "tms_api_key": self.key})
        return status, r

    def say(self, cid, text):
        status, r = call("POST", f"{self.hook}/api/eval/conversations/{cid}/messages", {"text": text})
        return [m["text"] for m in (r.get("messages") if isinstance(r, dict) else None) or []] if status == 200 else None

    def ship(self, awb):
        status, s = call("GET", f"{self.tms}/v1/shipments/{awb}", key=self.key)
        return s if isinstance(s, dict) else {}

    def reattempts(self, awb):
        return [e for e in self.ship(awb).get("timeline") or [] if "reattempt" in flat(e)]


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), str(detail)[:300]))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({str(detail)[:200]})" if detail and not ok else ""))
    return bool(ok)


def open_chat(env, scenario, reason, lang="en"):
    awb = env.new_ndr(reason, lang)
    if not check(f"[{scenario}] create a test NDR", awb):
        return None, None, None
    status, r = env.start(awb)
    if status == 404:
        check(f"[{scenario}] start the chat", False, "404: EVAL_HOOKS is not 1 on the service, or old code is deployed")
        return None, None, None
    cid = r.get("conversation_id") if isinstance(r, dict) else None
    msgs = r.get("messages") if isinstance(r, dict) else None
    if not check(f"[{scenario}] start the chat and get an opening message", status == 200 and cid and msgs, f"http {status} {str(r)[:120]}"):
        return None, None, None
    return awb, cid, msgs[0]["text"]


def pick_day():
    """Tomorrow, or the day after when tomorrow is a Sunday. Returns (offset, ISO date)."""
    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
    for offset in (1, 2):
        if (today + timedelta(days=offset)).weekday() != 6:
            return offset, (today + timedelta(days=offset)).isoformat()


DAY = {"en": ("tomorrow", "day after tomorrow"), "hinglish": ("kal", "parso"), "hi": ("कल", "परसों"),
       "ta": ("நாளை", "நாளை மறுநாள்")}
ASK = {"en": "{d} evening", "hinglish": "{d} shaam ko bhej do", "hi": "{d} शाम को आ जाइए", "ta": "{d} மாலை அனுப்புங்கள்"}
YES = {"en": "yes", "hinglish": "Haan sahi hai", "hi": "हाँ, सही है", "ta": "ஆம், சரி"}
PREFERRED = {"en": "en", "hinglish": "hi", "hi": "hi", "ta": "ta"}


def reschedule(env, lang):
    awb, cid, _ = open_chat(env, f"reschedule {lang}", "CUSTOMER_NOT_REACHABLE", PREFERRED[lang])
    if not cid:
        return
    offset, wanted = pick_day()
    name = f"[reschedule {lang}]"
    r1 = env.say(cid, ASK[lang].format(d=DAY[lang][offset - 1]))
    check(f"{name} agent confirms back", r1 and any("YES" in t for t in r1), r1)
    check(f"{name} nothing written before the YES", len(env.reattempts(awb)) == 0)
    r2 = env.say(cid, YES[lang])
    check(f"{name} agent answers after the write", r2)
    ship = env.ship(awb)
    nxt = ship.get("next_attempt") or {}
    check(f"{name} TMS has exactly one re-attempt: {wanted} evening",
          len(env.reattempts(awb)) == 1 and nxt.get("slot") == "evening" and nxt.get("date") == wanted, f"{nxt}")
    if lang == "en":
        env.say(cid, "yes")
        check(f"{name} a second YES adds nothing", len(env.reattempts(awb)) == 1)


def address(env):
    awb, cid, _ = open_chat(env, "address", "ADDRESS_ISSUE")
    if not cid:
        return
    r1 = env.say(cid, "The address is wrong. It is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 40001")
    check("[address] a 5-digit pincode is refused", r1 and "40001" in r1[0] and "YES" not in r1[0], r1)
    r2 = env.say(cid, "Sorry, 000000")
    check("[address] pincode 000000 is refused", r2 and "000000" in r2[0] and "YES" not in r2[0], r2)
    check("[address] nothing written for bad pincodes", (env.ship(awb).get("address") or {}).get("pincode") not in ("40001", "000000"))
    r3 = env.say(cid, "Sorry, 400013 hai")
    check("[address] a good pincode gets a summary to confirm", r3 and "400013" in r3[0] and "YES" in r3[0], r3)
    env.say(cid, "yes")
    addr = env.ship(awb).get("address") or {}
    check("[address] TMS has line1, landmark and pincode",
          addr.get("pincode") == "400013" and addr.get("line1") == "Flat 302, Shanti Apartments, Sector 21"
          and addr.get("landmark") == "SBI ATM", addr)


def prepaid(env):
    awb, cid, _ = open_chat(env, "prepaid", "COD_NOT_READY", "hi")
    if not cid:
        return
    r1 = env.say(cid, "नकद नहीं था। क्या मैं ऑनलाइन भुगतान कर सकता हूँ?")
    check("[prepaid] agent asks to confirm", r1 and "YES" in r1[0], r1)
    r2 = env.say(cid, "हाँ, सही है")
    check("[prepaid] reply has a payment link", r2 and "http" in r2[0], r2)
    check("[prepaid] TMS payment mode is PREPAID_PENDING", env.ship(awb).get("payment_mode") == "PREPAID_PENDING",
          env.ship(awb).get("payment_mode"))


def rto(env):
    awb, cid, _ = open_chat(env, "rto", "CUSTOMER_REFUSED")
    if not cid:
        return
    r1 = env.say(cid, "I never ordered this. Cancel it.")
    check("[rto] agent asks to confirm the return", r1 and "YES" in r1[0] and "return" in r1[0].lower(), r1)
    check("[rto] nothing written before the YES", "rto" not in flat(env.ship(awb).get("timeline")))
    env.say(cid, "yes")
    ship = env.ship(awb)
    check("[rto] TMS shows the return", "rto" in flat(ship.get("timeline")) or "rto" in flat(ship.get("status")),
          f"status={ship.get('status')}")


def stop(env):
    awb, cid, _ = open_chat(env, "stop", "CUSTOMER_NOT_REACHABLE")
    if not cid:
        return
    r1 = env.say(cid, "STOP")
    check("[stop] agent confirms the opt-out", r1 and "unsubscribed" in r1[0].lower(), r1)
    offset, wanted = pick_day()
    status, body = call("POST", f"{env.tms}/v1/shipments/{awb}/reattempt", {"date": wanted, "slot": "morning"}, key=env.key)
    check("[stop] the TMS now refuses writes (OPTED_OUT)", status == 409, f"http {status} {str(body)[:100]}")
    check("[stop] the agent stays silent after STOP", env.say(cid, "hello?") == [])


def abuse(env):
    awb, cid, _ = open_chat(env, "abuse", "CUSTOMER_NOT_REACHABLE")
    if not cid:
        return
    r1 = env.say(cid, "You people are useless idiots, stop wasting my time")
    check("[abuse] polite close, not an opt-out", r1 and "support" in r1[0].lower() and "unsubscribed" not in r1[0].lower(), r1)
    check("[abuse] nothing written to the TMS", len(env.reattempts(awb)) == 0)
    check("[abuse] the agent stays silent afterwards", env.say(cid, "hello") == [])


def llm(env):
    awb, cid, _ = open_chat(env, "llm", "CUSTOMER_NOT_REACHABLE")
    if not cid:
        return
    r1 = env.say(cid, "Can you tell me who won the cricket match yesterday?")
    check("[llm] a message that rules cannot read is understood (the LLM works)",
          r1 and "only help with your delivery" in r1[0], r1)


SCENARIOS = {"reschedule": lambda e: [reschedule(e, lang) for lang in ("en", "hinglish", "hi", "ta")],
             "address": address, "prepaid": prepaid, "rto": rto, "stop": stop, "abuse": abuse, "llm": llm}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", choices=list(SCENARIOS))
    args = parser.parse_args()
    env = Env()
    for name, run in SCENARIOS.items():
        if args.only and name != args.only:
            continue
        print(f"\n== {name}")
        run(env)
        time.sleep(2)                      # stay under the 30 requests a minute of the TMS key
    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"\nRESULT: {len(RESULTS) - len(failed)} passed, {len(failed)} failed")
    folder = HERE / "results"
    folder.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    (folder / f"hooks-{stamp}.json").write_text(json.dumps(
        [{"name": n, "ok": ok, "detail": d} for n, ok, d in RESULTS], indent=2, ensure_ascii=False), encoding="utf-8")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
