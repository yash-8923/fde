"""Check the TMS NDR list: how many NDRs exist, and where a new NDR appears.

Run from the project folder:   uv run checks/check_tms_total.py
It reads TMS_API_KEY from your .env by itself, so you do not need to pass anything.
It makes one new test NDR (not the pilot data). It takes about 30 seconds.
Results are saved in checks/results/. The key is never printed or saved.
"""
import json, math, os, sys, time, urllib.error, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PER_PAGE = 50
LAST_CALL = [0.0]
LOG = []


def load_env():
    for path in (HERE.parent / ".env", HERE / ".env", Path.cwd() / ".env"):
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def call(method, path, body=None):
    """One request, spaced out. Retries 429 and 5xx. Returns (status, parsed reply)."""
    base = os.environ.get("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")
    for attempt in range(5):
        time.sleep(max(0, 2.4 - (time.time() - LAST_CALL[0])))
        LAST_CALL[0] = time.time()
        req = urllib.request.Request(
            base + path, method=method, data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {os.environ['TMS_API_KEY']}",
                     "Content-Type": "application/json", "User-Agent": "tms-check/0.1"})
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
        LOG.append({"method": method, "path": path, "status": status})
        if status == 401:
            sys.exit("401: TMS_API_KEY in .env is wrong or missing.")
        if status == 429:
            time.sleep(float(retry_after) if retry_after.replace(".", "").isdigit() else 5)
        elif status >= 500 or status == 0:
            continue
        else:
            break
    return status, parsed


def items(reply):
    if isinstance(reply, dict):
        data = reply.get("data")
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return [data]
        if "awb" in reply:
            return [reply]
    return reply if isinstance(reply, list) else []


def look(reply, status):
    rows = items(reply)
    ids = [r.get("ndr_id") for r in rows]
    meta = {k: reply.get(k) for k in ("page", "per_page", "total", "next_page")} if isinstance(reply, dict) else {}
    return {"http": status, "count": len(rows), **meta, "first": ids[0] if ids else None, "last": ids[-1] if ids else None}


def position(reply, awb):
    for i, row in enumerate(items(reply)):
        if row.get("awb") == awb:
            return i
    return None


def main():
    load_env()
    if not os.environ.get("TMS_API_KEY"):
        sys.exit("TMS_API_KEY not found. Put it in .env in the project folder.")
    out, lines = {}, []

    def say(text):
        lines.append(text)
        print(text)

    s, r = call("GET", f"/v1/ndr?status=open&page=1&per_page={PER_PAGE}")
    out["open_page1_before"] = look(r, s)
    total_before = out["open_page1_before"].get("total")
    say(f"open NDRs before: total={total_before}, page size={out['open_page1_before'].get('per_page')}")

    s, r = call("GET", f"/v1/ndr?status=closed&page=1&per_page={PER_PAGE}")
    out["closed_page1"] = look(r, s)
    say(f"closed NDRs: total={out['closed_page1'].get('total')}")

    s, new = call("POST", "/v1/sandbox/ndr", {"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en",
                                             "customer_name": "Total Check"})
    awb = new.get("awb") if isinstance(new, dict) else None
    out["created"] = {"http": s, "awb": awb, "ndr_id": new.get("ndr_id") if isinstance(new, dict) else None}
    if not awb:
        sys.exit(f"Could not create a test NDR: {s} {new}")

    s, r = call("GET", f"/v1/ndr?status=open&page=1&per_page={PER_PAGE}")
    out["open_page1_after"] = look(r, s)
    total_after = out["open_page1_after"].get("total")
    where = {"page 1": position(r, awb)}
    say(f"open NDRs after creating one: total={total_after}")
    say("total grows when an NDR is created: " + ("yes" if None not in (total_before, total_after) and total_after == total_before + 1 else "no / unknown"))

    if isinstance(total_after, int):
        last = max(1, math.ceil(total_after / PER_PAGE))
        for n in (last, last + 1):
            s, r = call("GET", f"/v1/ndr?status=open&page={n}&per_page={PER_PAGE}")
            out[f"open_page{n}"] = look(r, s)
            where[f"page {n}"] = position(r, awb)
            say(f"page {n}: {out[f'open_page{n}']['count']} items, next_page={out[f'open_page{n}'].get('next_page')}")

    s, r = call("GET", f"/v1/ndr?awb={awb}")
    out["by_awb"] = look(r, s)
    say(f"lookup by AWB: http {s}, {out['by_awb']['count']} item(s)")
    found = {k: v for k, v in where.items() if v is not None}
    say(f"new NDR position: {found or 'not found on page 1, the last page, or the page after it'}")
    out["new_ndr_position"] = found

    stamp = time.strftime("%Y%m%d-%H%M%S")
    folder = HERE / "results"
    folder.mkdir(exist_ok=True)
    out["requests"] = LOG
    (folder / f"tms-total-{stamp}.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    (folder / f"tms-total-{stamp}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nsaved in {folder}/tms-total-{stamp}.*")


if __name__ == "__main__":
    main()
