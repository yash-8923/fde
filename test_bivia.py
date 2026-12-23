"""Test Bivia as the intent reader.

    uv sync
    cp .env.example .env      # paste your key
    uv run --env-file .env test_bivia.py --limit 5    # quick check
    uv run --env-file .env test_bivia.py              # all cases
"""
import argparse, json, logging, os, re, sys, time, urllib.error, urllib.request
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).parent
CONTEXT = ("A customer replies in a delivery chat after a failed parcel delivery. "
           "The reply is in English, Hindi, Hinglish or Tamil. ")
# field -> (question, {choice text sent to Bivia: our label})
QUESTIONS = {
    "intent": ("What does the customer want or say?", {
        "wants delivery, on a new day or time": "reschedule",
        "says the address is wrong": "change_address",
        "wants to pay online": "pay_online",
        "wants to cancel or return the order": "cancel_order",
        "asks for a discount or refund": "discount_or_refund",
        "is abusive or complains": "abuse_or_complaint",
        "talks about an unrelated topic": "off_topic",
        "only says yes, that is correct": "confirm_yes",
        "only says no, that is wrong": "deny_no",
        "is vague or undecided": "unclear",
    }),
    "day": ("On which day does the customer want the delivery?", {
        "today": "today", "tomorrow": "tomorrow", "day after tomorrow": "day_after_tomorrow",
        "three days from today": "in_3_days", "no day is given": "not_said",
    }),
    "slot": ("At which time of day does the customer want the delivery?", {
        "morning": "morning", "afternoon": "afternoon", "evening": "evening",
        "no time is given": "not_said",
    }),
}


def ask(field, text):
    question, choices = QUESTIONS[field]
    body = json.dumps({"state": text, "question": CONTEXT + question, "choices": list(choices)}).encode()
    req = urllib.request.Request(
        os.environ.get("BIVIA_BASE_URL", "https://api.articul8.ai/bivia").rstrip("/") + "/choice",
        data=body,
        headers={"Authorization": f"Bearer {os.environ['BIVIA_API_KEY']}",
                 "Content-Type": "application/json", "User-Agent": "bivia-test/0.1"})
    for attempt in range(4):
        start = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.load(resp)
            return {"value": choices.get(data.get("value")), "probability": data.get("probability"),
                    "status": data.get("status"), "ms": round((time.perf_counter() - start) * 1000),
                    "raw": data}
        except urllib.error.HTTPError as e:
            detail = f"HTTP {e.code}: {e.read().decode(errors='replace')[:300]}"
            if e.code in (401, 402, 403):
                sys.exit(f"Stopped. Check your key and quota. {detail}")
            if e.code != 429 and e.code < 500:
                raise RuntimeError(detail)
            wait = e.headers.get("Retry-After", "")
            wait = int(wait) if wait.isdigit() else 2 ** attempt
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            detail, wait = str(e), 2 ** attempt
        logging.warning("retry %s for %s: %s", attempt + 1, field, detail)
        time.sleep(wait)
    raise RuntimeError(detail)


def judge(case, answers, threshold):
    """Return (intent_ok, handoff, wrong_accepted)."""
    accepted = {f: a["value"] is not None and (a["probability"] or 0) >= threshold
                for f, a in answers.items()}
    handoff = not all(accepted.values()) or answers["intent"]["value"] == "unclear"
    wrong = any(accepted[f] and answers[f]["value"] != case[f] for f in answers)
    # A handoff means no action, so a wrong field cannot do harm.
    return answers["intent"]["value"] == case["intent"], handoff, wrong and not handoff


def summary(rows):
    groups = defaultdict(list)
    for r in rows:
        for key in ("ALL", "lang=" + r["lang"], "source=" + r["source"]):
            groups[key].append(r)
    pct = lambda n, d: f"{100 * n / d:5.1f}%" if d else "    -"
    lines = [f"{'group':<16}{'cases':>6}{'intent':>8}{'day':>8}{'slot':>8}{'handoff':>9}{'wrong':>8}"]
    for name, g in sorted(groups.items()):
        line = f"{name:<16}{len(g):>6}{pct(sum(r['intent_ok'] for r in g), len(g)):>8}"
        for f in ("day", "slot"):
            with_f = [r for r in g if f in r["answers"]]
            line += f"{pct(sum(r['answers'][f]['value'] == r['expected'][f] for r in with_f), len(with_f)):>8}"
        clear = [r for r in g if r["expected"]["intent"] != "unclear"]
        line += f"{pct(sum(r['handoff'] for r in clear), len(clear)):>9}{pct(sum(r['wrong_accepted'] for r in g), len(g)):>8}"
        lines.append(line)
    ms = sorted(a["ms"] for r in rows for a in r["answers"].values())
    lines.append(f"latency per call: median {ms[len(ms) // 2]} ms, p95 {ms[int(len(ms) * .95)]} ms")
    lines.append("targets per language: intent >= 90%, wrong < 2%, handoff < 15%")
    return "\n".join(lines)


def selftest():
    case = {"intent": "reschedule", "day": "tomorrow"}
    a = lambda v, p: {"value": v, "probability": p}
    assert judge(case, {"intent": a("reschedule", .9), "day": a("tomorrow", .9)}, .8) == (True, False, False)
    assert judge(case, {"intent": a("cancel_order", .9), "day": a("tomorrow", .9)}, .8) == (False, False, True)
    assert judge(case, {"intent": a("reschedule", .9), "day": a("today", .5)}, .8) == (True, True, False)
    assert judge(case, {"intent": a(None, None), "day": a("tomorrow", .9)}, .8) == (False, True, False)
    print("selftest passed")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, help="run only the first N cases of each language")
    parser.add_argument("--selftest", action="store_true", help="check the scoring, no API call")
    args = parser.parse_args()
    if args.selftest:
        return selftest()
    if not os.environ.get("BIVIA_API_KEY"):
        sys.exit("BIVIA_API_KEY is empty. Put it in .env and use: uv run --env-file .env test_bivia.py")

    out = HERE / "results" / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.FileHandler(out / "run.log", encoding="utf-8"), logging.StreamHandler()])
    cases = [json.loads(line) for line in (HERE / "cases.jsonl").read_text(encoding="utf-8").splitlines() if line]
    if args.limit:
        seen = defaultdict(int)
        picked = []
        for c in cases:
            seen[c["lang"]] += 1
            if seen[c["lang"]] <= args.limit:
                picked.append(c)
        cases = picked
    threshold = float(os.environ.get("BIVIA_THRESHOLD") or 0.8)

    rows, errors = [], 0
    with open(out / "results.jsonl", "w", encoding="utf-8") as f:
        for n, case in enumerate(cases, 1):
            text = re.sub(r"\d{6,}", "<NUM>", case["text"])  # never send a phone number or pincode
            fields = [k for k in QUESTIONS if k in case]
            row = {"id": case["id"], "lang": case["lang"], "source": case["source"], "text": text,
                   "expected": {k: case[k] for k in fields}}
            try:
                row["answers"] = {k: ask(k, text) for k in fields}
            except RuntimeError as e:
                errors += 1
                row["error"] = str(e)
                logging.error("%s %s", case["id"], e)
            else:
                row["intent_ok"], row["handoff"], row["wrong_accepted"] = judge(case, row["answers"], threshold)
                rows.append(row)
                logging.info("%d/%d %s %s", n, len(cases), case["id"], " ".join(
                    f"{k}={a['value']}({a['probability']}) want={case[k]}" for k, a in row["answers"].items()))
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()

    text = summary(rows) if rows else "no successful calls"
    text += f"\nfailed cases (not scored): {errors}\nthreshold: {threshold}"
    (out / "summary.txt").write_text(text + "\n", encoding="utf-8")
    print(f"\n{text}\n\nsaved in {out}")


if __name__ == "__main__":
    main()
