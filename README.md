# Dellivery NDR Rescue

An AI agent that contacts customers in chat after a failed COD delivery, fixes the problem
(new slot, corrected address, switch to prepaid) and writes the result back to the TMS.

Status: the TMS client, safe writes, polling, and the conversation agent with the test hooks are built.
The chat page and the ops console are not built yet.

## Approach

Rules read the clear parts of a message (STOP, days, slots, addresses, common phrases).
A small LLM returns only JSON fields for the rest. Code makes every decision and sends every
reply from fixed templates in four languages, so the model cannot make promises.
Addresses, pincodes and phone numbers are read by rules and never sent to the LLM.

## How it works

- `app/tms.py`: TMS client. Rate limit (28 a minute for each key), retries with backoff, pagination.
- `app/outbox.py`: every write is saved first, with a key made from the decision. A retry
  uses the same key, so the TMS never applies a write twice. A changed decision gets a new key.
- `app/tick.py`: the background job. It reads the last pages of the NDR list, reads all pages
  every 30 minutes, opens a chat for each new NDR, sends the one reminder, and retries unfinished
  writes. It stops by itself after 20 seconds.
- `app/understand.py`: reads a message (rules, address parser, guarded LLM call).
- `app/agent.py`: the conversation engine. It collects the answer, confirms it back, and only
  after a YES writes to the TMS. STOP opts out. Abuse closes the chat politely.
- `app/lang.py`: the reply templates (English, Hinglish, Hindi, Tamil). A native speaker
  must check the Hindi, Hinglish and Tamil text.
- `app/main.py`: `GET /health`, `POST /internal/tick` and `GET /internal/status` (both need the
  `X-Cron-Secret` header), and the test hooks.

An outside cron job calls `/internal/tick` every minute. This also keeps a free Render
service awake. State lives in Postgres, so a restart loses nothing.

## Test hooks

Set `EVAL_HOOKS=1` to turn them on.

- `POST /api/eval/conversations` with `{"awb", "tms_api_key"}` starts the chat and returns
  `{"conversation_id", "messages": [{"text"}]}`.
- `POST /api/eval/conversations/{id}/messages` with `{"text"}` returns the agent's replies
  after any TMS write has finished.

## Run it

```bash
uv sync
cp .env.example .env     # fill in DATABASE_URL, APP_SECRET, CRON_SECRET, TMS_API_KEY, LLM_*
uv run --env-file .env uvicorn app.main:app --reload
```

On Render, the start command is `uvicorn app.main:app --host 0.0.0.0 --port $PORT`.

## Tests

```bash
uv run pytest                                           # database tests are skipped
TEST_DATABASE_URL=postgresql://... uv run pytest        # all tests, on an empty Postgres database
```

The tests delete all rows in the app tables. Never point `TEST_DATABASE_URL` at real data.

## Model experiments

| File | Purpose |
|---|---|
| `test_bivia.py` | Tests Bivia as the intent reader |
| `test_llm.py` | Tests the pipeline: rules, then an LLM that returns JSON fields |
| `cases.jsonl` | Test messages in English, Hindi, Hinglish and Tamil |
| `probe_tms.py`, `checks/` | Scripts that probe the TMS sandbox |

```bash
uv run --env-file .env test_llm.py --limit 5
```

Results are written to `results/`, which Git ignores.
