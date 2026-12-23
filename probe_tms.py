"""Probe the Dellivery TMS sandbox. It answers the questions that decide how we write safely.

    uv run --env-file .env probe_tms.py            # about 2 minutes
    uv run --env-file .env probe_tms.py --pages 40 # also read all pages of open NDRs

Needs TMS_API_KEY in .env. It makes new test NDRs, so it does not touch the pilot data.
It saves every request and reply in results/tms-probe-<time>.jsonl. The key is not saved.
"""
import argparse, json, os, sys, time, uuid, urllib.error, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = os.environ.get("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")
LOG, NOTES, LAST = [], [], [0.0]
IST = timezone(timedelta(hours=5, minutes=30))


def call(method, path, body=None, key=None, retry_5xx=False):
    """One request, spaced to stay under 30 a minute. Returns (status, parsed reply)."""
    for attempt in range(4):
        time.sleep(max(0, 2.4 - (time.time() - LAST[0])))
        LAST[0] = time.time()
        headers = {"Authorization": f"Bearer {os.environ['TMS_API_KEY']}", "Content-Type": "application/json",
                   "User-Agent": "tms-probe/0.1"}
        if key:
            headers["Idempotency-Key"] = key
        req = urllib.request.Request(BASE + path, method=method, headers=headers,
                                     data=None if body is None else json.dumps(body).encode())
        start = time.perf_counter()
        retry_after = ""
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                status, text = resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            status, text, retry_after = e.code, e.read().decode(errors="replace"), e.headers.get("Retry-After", "")
        except (urllib.error.URLError, TimeoutError) as e:
            status, text = 0, repr(e)
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = text
        shown = parsed if not path.startswith("/v1/ndr") else str(parsed)[:1500]
        LOG.append({"method": method, "path": path, "body": body, "idempotency_key": key, "status": status,
                    "reply": shown, "ms": round((time.perf_counter() - start) * 1000)})
        if status == 429:
            time.sleep(float(retry_after) if retry_after.replace(".", "").isdigit() else 5)
            continue
        if (status >= 500 or status == 0) and retry_5xx and attempt < 3:
            continue
        break
    return status, parsed


def find(obj, name):
    if isinstance(obj, dict):
        if name in obj and isinstance(obj[name], (str, int)):
            return obj[name]
        for v in obj.values():
            if (r := find(v, name)) is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            if (r := find(v, name)) is not None:
                return r


def new_ndr(reason="CUSTOMER_NOT_REACHABLE"):
    status, reply = call("POST", "/v1/sandbox/ndr", {"reason_code": reason, "language": "en",
                                                     "customer_name": "Probe Test"}, retry_5xx=True)
    awb = find(reply, "awb")
    if status == 401:
        sys.exit("401: check TMS_API_KEY in .env")
    if not awb:
        sys.exit(f"Could not find an AWB in the reply: {status} {reply}")
    return awb


def events(awb):
    """(number of re-attempt events, number of all events) in the shipment timeline."""
    _, ship = call("GET", f"/v1/shipments/{awb}", retry_5xx=True)
    timeline = ship.get("timeline") if isinstance(ship, dict) else None
    timeline = timeline if isinstance(timeline, list) else []
    flat = lambda e: json.dumps(e).lower().replace("-", "").replace("_", "")
    return sum("reattempt" in flat(e) for e in timeline), len(timeline)


def note(text):
    NOTES.append(text)
    print(text)


def valid_date():
    today = datetime.now(IST).date()
    return next((today + timedelta(d)).isoformat() for d in range(4) if (today + timedelta(d)).weekday() != 6)


def pagination(pages):
    note("\n== 1. Pagination and order")
    awb = new_ndr()
    seen, ids, stamps, where = [], [], [], None
    for page in range(1, pages + 1):
        status, reply = call("GET", f"/v1/ndr?status=open&page={page}&per_page=50", retry_5xx=True)
        items = next((v for v in reply.values() if isinstance(v, list)), []) if isinstance(reply, dict) else []
        for pos, item in enumerate(items):
            ids.append(item.get("ndr_id") or item.get("awb"))
            stamps.append(item.get("attempted_at", ""))
            if item.get("awb") == awb:
                where = f"page {page}, position {pos}"
        keys = sorted(reply.keys()) if isinstance(reply, dict) else "?"
        note(f"page {page}: status {status}, {len(items)} items, next_page={reply.get('next_page') if isinstance(reply, dict) else '?'}, keys={keys}")
        if not isinstance(reply, dict) or not reply.get("next_page"):
            break
    note(f"duplicates across pages: {len(ids) - len(set(ids))}")
    note(f"new NDR found at: {where or f'not in the first {pages} pages'}")
    order = "oldest first" if stamps == sorted(stamps) else "newest first" if stamps == sorted(stamps, reverse=True) else "not sorted by attempted_at"
    note(f"order of attempted_at: {order}")


def idempotency():
    note("\n== 2. Idempotency on re-attempt")
    awb, key, date = new_ndr(), str(uuid.uuid4()), valid_date()
    body = {"date": date, "slot": "morning", "note": "probe"}
    steps = [("first send, key K", body, key), ("same key, same body", body, key),
             ("same key, different body", {**body, "slot": "evening"}, key),
             ("no key, same body", body, None), ("new key, different body", {**body, "slot": "afternoon"}, str(uuid.uuid4()))]
    for label, payload, k in steps:
        status, reply = call("POST", f"/v1/shipments/{awb}/reattempt", payload, key=k)
        re_events, total = events(awb)
        note(f"{label}: status {status}, re-attempt events now {re_events} (all events {total}), reply {str(reply)[:160]}")
        if status >= 500 or status == 0:
            note("   ^ this write failed. The event count shows whether it was applied anyway (a lost response).")


def validation():
    note("\n== 3. Validation errors")
    awb, today = new_ndr(), datetime.now(IST).date()
    sunday = next(today + timedelta(d) for d in range(1, 8) if (today + timedelta(d)).weekday() == 6)
    for label, payload in [("yesterday", {"date": (today - timedelta(1)).isoformat(), "slot": "morning"}),
                           ("5 days ahead", {"date": (today + timedelta(5)).isoformat(), "slot": "morning"}),
                           ("next Sunday", {"date": sunday.isoformat(), "slot": "morning"}),
                           ("bad slot", {"date": valid_date(), "slot": "night"}),
                           ("no date", {"slot": "morning"})]:
        status, reply = call("POST", f"/v1/shipments/{awb}/reattempt", payload, key=str(uuid.uuid4()))
        note(f"{label}: status {status}, reply {str(reply)[:200]}")


def other_writes():
    note("\n== 4. Pincode and the other writes")
    for pin in ("400013", "000000", "12345"):
        status, reply = call("GET", f"/v1/pincodes/{pin}", retry_5xx=True)
        note(f"pincode {pin}: status {status}, reply {str(reply)[:200]}")
    awb = new_ndr("ADDRESS_ISSUE")
    for label, path, payload in [
            ("address, bad pincode", "address", {"line1": "12 Test Road", "landmark": "near park", "city": "Mumbai", "pincode": "000000"}),
            ("address, good pincode", "address", {"line1": "12 Test Road", "landmark": "near park", "city": "Mumbai", "pincode": "400013"}),
            ("payment mode prepaid", "payment-mode", {"mode": "prepaid"}),
            ("opt-out", "opt-out", {}),
            ("re-attempt after opt-out", "reattempt", {"date": valid_date(), "slot": "morning"}),
            ("rto", "rto", {"reason": "probe"}),
            ("re-attempt after rto", "reattempt", {"date": valid_date(), "slot": "morning"})]:
        status, reply = call("POST", f"/v1/shipments/{awb}/{path}", payload, key=str(uuid.uuid4()))
        note(f"{label}: status {status}, reply {str(reply)[:200]}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pages", type=int, default=3)
    args = parser.parse_args()
    if not os.environ.get("TMS_API_KEY"):
        sys.exit("TMS_API_KEY is empty. Put it in .env and use: uv run --env-file .env probe_tms.py")
    for step in (lambda: pagination(args.pages), idempotency, validation, other_writes):
        step()
    total = len(LOG)
    note(f"\n== 5. Reliability\nrequests {total}, 5xx or no reply {sum(r['status'] >= 500 or r['status'] == 0 for r in LOG)}, "
         f"429 {sum(r['status'] == 429 for r in LOG)}")
    out = Path(__file__).parent / "results"
    out.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    (out / f"tms-probe-{stamp}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in LOG), encoding="utf-8")
    (out / f"tms-probe-{stamp}.txt").write_text("\n".join(NOTES) + "\n", encoding="utf-8")
    print(f"\nsaved in {out}/tms-probe-{stamp}.*")


if __name__ == "__main__":
    main()
