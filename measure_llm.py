"""Accuracy, error rate, tokens and INR cost of the LIVE message reader (app/understand.py).

    uv run --env-file .env measure_llm.py --limit 5
    uv run --env-file .env measure_llm.py --in-price 0.1 --out-price 0.5 --usd-inr 90
Prices are USD per 1 million tokens. Use your provider's real prices. Never writes to the TMS.
"""
import argparse, io, json, os, time, urllib.request
from collections import defaultdict
from pathlib import Path

from app import understand

usage = {"calls": 0, "http_errors": 0, "input": 0, "output": 0}
real_urlopen = urllib.request.urlopen


def counting_urlopen(*args, **kwargs):
    """Same call as before, but keeps the token counts from each reply."""
    usage["calls"] += 1
    try:
        with real_urlopen(*args, **kwargs) as resp:
            raw = resp.read()
    except Exception:
        usage["http_errors"] += 1
        raise
    u = json.loads(raw).get("usage") or {}
    usage["input"] += u.get("prompt_tokens", 0)
    usage["output"] += u.get("completion_tokens", 0)
    return io.BytesIO(raw)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--file", default="cases.jsonl", help="one JSON per line: text, lang, intent, day, slot")
    p.add_argument("--limit", type=int)
    p.add_argument("--in-price", type=float)
    p.add_argument("--out-price", type=float)
    p.add_argument("--usd-inr", type=float)
    p.add_argument("--messages", type=float, default=3, help="ASSUMED customer messages in one chat")
    p.add_argument("--sleep", type=float, default=0, help="seconds between cases, for rate limits")
    args = p.parse_args()
    missing = [k for k in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL") if not os.environ.get(k)]
    if missing:
        raise SystemExit("Missing in .env: " + ", ".join(missing))
    urllib.request.urlopen = counting_urlopen

    cases = [json.loads(l) for l in Path(args.file).read_text(encoding="utf-8").splitlines() if l.strip()][:args.limit]
    stats = defaultdict(lambda: {"cases": 0, "right": 0, "wrong": 0, "handoff": 0})
    failures = []
    for case in cases:
        got = understand.read(case["text"])
        keys = [k for k in ("intent", "day", "slot") if k in case]
        if any(got[k] is None for k in keys):
            result = "handoff"                                   # not sure, so a person takes it
        else:
            result = "right" if all(got[k] == case[k] for k in keys) else "wrong"
        if result != "right":
            failures.append(f"{case.get('id')} {result}: got " + " ".join(f"{k}={got[k]}/{case[k]}" for k in keys))
        for group in ("ALL", case.get("lang", "?")):
            stats[group]["cases"] += 1
            stats[group][result] += 1
        time.sleep(args.sleep)

    lines = [f"model: {os.environ['LLM_MODEL']}   file: {args.file}", "group     cases  right%  wrong%  handoff%"]
    for group, s in stats.items():
        n = s["cases"]
        lines.append(f"{group:<9} {n:>5}  {100 * s['right'] / n:6.1f}  {100 * s['wrong'] / n:6.1f}  {100 * s['handoff'] / n:8.1f}")
    calls = usage["calls"]
    lines.append(f"LLM calls: {calls} for {len(cases)} messages; API errors: {usage['http_errors']}"
                 + (f" ({100 * usage['http_errors'] / calls:.1f}%)" if calls else ""))
    lines.append(f"tokens: input {usage['input']}, output {usage['output']}")
    if None not in (args.in_price, args.out_price, args.usd_inr) and cases:
        inr = (usage["input"] * args.in_price + usage["output"] * args.out_price) / 1e6 * args.usd_inr
        chat = inr / len(cases) * args.messages
        lines.append(f"LLM cost: INR {inr:.4f} total, INR {chat:.4f} per chat ({args.messages} messages, assumed)")
        for rate in (0.3, 0.5, 0.7):
            lines.append(f"  per rescued shipment at {rate:.0%} rescue rate (assumed): INR {chat / rate:.4f}")
        lines.append("Not included: hosting, database, real WhatsApp fees.")
    report = "\n".join(lines + [""] + failures)
    out = Path("results") / f"measure-{time.strftime('%Y%m%d-%H%M%S')}.txt"
    out.parent.mkdir(exist_ok=True)
    out.write_text(report + "\n", encoding="utf-8")
    print(report + f"\n\nsaved in {out}")


if __name__ == "__main__":
    main()
