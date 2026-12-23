# Dellivery NDR Rescue

An AI agent that contacts customers in chat after a failed COD delivery, fixes the problem
(new slot, corrected address, switch to prepaid) and writes the result back to the TMS.

Status: the foundation is built (TMS client, safe writes, polling, background tick).
The conversation agent, chat, and ops console are not built yet.

## Approach

Rules read the clear parts of a message (STOP, days, slots, addresses, common phrases).
A small LLM returns only JSON fields for the rest. Code makes every decision and sends every
reply from fixed templates, so the model cannot make promises.

## How it works

- `app/tms.py`: TMS client. Rate limit (28 a minute for each key), retries with backoff, pagination.
- `app/outbox.py`: every write is saved first, with a key made from the decision. A retry
  uses the same key, so the TMS never applies a write twice. A changed decision gets a new key.
- `app/tick.py`: the background job. It reads the last pages of the NDR list, reads all pages
  every 30 minutes, and retries unfinished writes. It stops by itself after 20 seconds.
- `app/main.py`: `GET /health` and `POST /internal/tick` (needs the `X-Cron-Secret` header).

An outside cron job calls `/internal/tick` every minute. This also keeps a free Render
service awake. State lives in Postgres, so a restart loses nothing.

## Run it

```bash
uv sync
cp .env.example .env     # fill in DATABASE_URL, APP_SECRET, CRON_SECRET, TMS_API_KEY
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
