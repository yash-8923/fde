"""G1, LLM part: ask the live LLM about the sample messages that rules cannot decide. No database.

uv run --env-file .env g1_llm.py      -> results/g1-llm-answers.jsonl
"""
import json, os, sys, time
from pathlib import Path

from app import understand

if not all(os.environ.get(k) for k in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL")):
    sys.exit("set LLM_API_KEY, LLM_BASE_URL and LLM_MODEL (use --env-file .env)")
sys.stdout.reconfigure(encoding="utf-8")  # Git Bash on Windows cannot print Hindi or Tamil by default

out = Path("results/g1-llm-answers.jsonl")
out.parent.mkdir(exist_ok=True)
with out.open("w", encoding="utf-8") as f:
    for line in Path("g1_llm_cases.jsonl").read_text(encoding="utf-8").splitlines():
        text = json.loads(line)["text"]
        start = time.time()
        answer = understand.llm_read(text)
        row = json.dumps({"text": text, "answer": answer, "seconds": round(time.time() - start, 2)}, ensure_ascii=False)
        f.write(row + "\n")
        print(row)
print("saved", out, "model", os.environ["LLM_MODEL"])
