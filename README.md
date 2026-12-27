# Dellivery NDR Rescue

My agent reaches customers after a failed cash-on-delivery (COD) delivery, fixes the problem in chat, and writes the result back to the transport management system (TMS).

- **Live:** [ops console](https://fde-22cl.onrender.com/console) (open a chat with "Open customer chat") · [health](https://fde-22cl.onrender.com/health)
- **Docs:** [architecture](https://github.com/yash-8923/fde/blob/main/docs/architecture.md) · [discovery note](docs/discovery.md) · [API spec](docs/api.md) · [deployment](docs/deploy.md) · [health](https://fde-22cl.onrender.com/health)
- **Source:** [repo](https://github.com/yash-8923/fde) · [issues](https://github.com/yash-8923/fde/issues) · [PRs](https://github.com/yash-8923/fde/pulls)

## Brief coverage

| Item | Status | What works | Proof |
|---|---|---|---|
| M1 Discovery | Done | Users, process, metrics, scope, risks | [docs/discovery.md](docs/discovery.md) |
| M2 TMS integration | Done | Retry, backoff, rate limit, pagination, idempotent writes | `app/tms.py`, `app/outbox.py`, `tests/` |
| M3 Agent | Done | Four languages, confirm-back, one reminder, polite close | `app/agent.py`, `checks/check_hooks.py`, `tests/` |
| M4 Write-back and timeline | Done | Re-attempt, address, prepaid, RTO; per-shipment timeline | Live checks, console "Timeline" tab |
| M5 Ops console | Done | Live list, filters, chat view, takeover, metrics | [Console](https://fde-22cl.onrender.com/console) |
| M6 Safety | Done | Masking before the LLM, fixed templates, STOP | `app/understand.py`, `app/lang.py` |
| G1 Eval and cost | Done | 121 labelled messages, measured LLM cost | `measure_llm.py` |
| G2 Per-brand config | Configurable | All brands share one configuration | |
| Bonus: pincode and scripts | Done | Pincode serviceability check, Hindi and Tamil script replies | Live checks |
| Bonus: voice call | Next | Silent customers get a reminder, then a person | |

## Measured results

- **Live, on Render with the TMS sandbox:** all checks in `checks/check_hooks.py` pass: reschedule in four languages, address and bad pincode, prepaid link, RTO, STOP, abuse close.
- **Automated tests:** 109 passed at the last full run, against a TMS that fails, rate-limits and loses replies.
- **Message reading, 121 labelled messages:**

| Model | Right | Wrong | Handed to a person | Cost of the run |
|---|---|---|---|---|
| `mistral-5-nano` (chosen) | 99.2% | 0.8% | 0% | ₹0.10 |
| `gpt-oss-120b` | 97.5% | 1.7% | 0.8% | ₹0.95 |

The one remaining error is a Tamil complaint that the agent reads as "no". The set guided my rule work, so it measures regressions better than performance on new customers.

**Cost per transaction** (AIML list price, ₹90 per USD):

| Unit | LLM cost |
|---|---|
| One LLM call (35 calls in the run) | ₹0.0029 |
| One customer message, averaged over 121 | ₹0.0008 |
| Rescued shipment, reschedule flow (request, then YES) | about ₹0.003 |

Rules read the YES, so this flow needs at most one LLM call for the request. Longer chats cost more. Each RTO costs the brand ₹150 to ₹200.

## Decisions I made

| I chose | Reason | Trade-off |
|---|---|---|
| The LLM returns labels, code decides, templates reply | The model has no way to write a promise or call the TMS | Replies sound plain |
| Confirm before every write | A misread day or address gets caught | One extra message |
| Outbox row and key saved before each write | A retry after a lost reply reuses the key. A changed decision gets a new key, because the sandbox ignores a new body under an old key | More code and state |
| Rules first | Most test messages need no LLM call | Rules need upkeep |
| One service, Postgres, external cron | Restart-safe, and I can explain all of it | Higher volume needs a connection pool and workers |

## What I tested, rejected and fixed

- **Rejected** a single external classifier as the reader: it accepted wrong actions on 25% of 20 sample cases.
- **Fixed** an opt-out bug that live checks exposed. Sandbox NDRs share one phone, so one STOP blocked every later chat. STOP now applies per shipment, and `OPT_OUT_SCOPE=phone` restores phone-wide blocking.
- **Switched** models after measuring both on the same 121 messages.

## Architecture

```mermaid
flowchart LR
  CRON[Cron, every minute] --> TICK[tick: poll, open chat, remind, retry]
  TMS[(Dellivery TMS)] --> TICK
  CUST[Chat page and test hooks] --> AGENT[agent: state machine]
  AGENT --> READ[understand: rules, then LLM]
  AGENT --> OUT[outbox]
  OUT --> TMS
  TICK --> DB[(Postgres)]
  AGENT --> DB
  OPS[Ops console] --> API[console API] --> DB
```

| File | Job |
|---|---|
| `app/tms.py` | 28 requests a minute per key, retries that honour `Retry-After`, pagination |
| `app/outbox.py` | Key = hash(tenant, NDR, action, body), 60 s lease, 8 attempts, reply check |
| `app/tick.py` | Polling, one reminder, retry of pending writes |
| `app/understand.py` | STOP, days, slots and addresses by rules, then a guarded LLM call |
| `app/agent.py` | Collect, confirm, write; refusal, abuse, opt-out, handoff |
| `app/api.py`, `app/static/` | Customer chat and ops console |

## Failure handling

| Failure | Behaviour |
|---|---|
| TMS 5xx, timeout or 429 | Retry with backoff; the tick retries pending writes |
| TMS refuses a write | Marked failed and shown in the timeline |
| LLM down or invalid output | Rules continue; the agent asks again, then hands over |
| Customer silent | One reminder, then handoff |

## Limits and next steps

| Gap | Fallback today | Next step |
|---|---|---|
| Full replay of the 300 sample conversations | 121 labelled messages | Conversation-level replay |
| Lost write reply proven on a fake TMS | Same-key retry | Fault test with the TMS owner |
| Console is open for review | Sandbox data only; `CONSOLE_PASSWORD` turns login on | Roles and mandatory login |
| Customer names in free text reach the LLM | Addresses and phones stay out | Name masking |
| A chat opens for every new NDR | `AUTO_CONTACT=0` stops it | Per-brand limits and quiet hours |

## Build log (December 2026)

| Date | Work |
|---|---|
| 21 | Compared message readers; chose rules plus a structured LLM |
| 22 | Project setup, TMS sandbox probes |
| 23 | TMS client, outbox, polling, tests |
| 24 to 26 | Agent, four languages, test hooks, opt-out fix |
| 27 | Console, chat page, model comparison, documents |

Scope, probes, live tests and product decisions are mine. AI coding tools helped write parts of the code.

## Run it

```bash
uv sync
cp .env.example .env     # DATABASE_URL, APP_SECRET, CRON_SECRET, TMS_API_KEY, LLM_*
uv run --env-file .env uvicorn app.main:app --reload
uv run pytest                                      # set TEST_DATABASE_URL to an empty database for all tests
uv run checks/check_hooks.py                       # live checks
uv run --env-file .env measure_llm.py              # accuracy, tokens (add price flags for cost)
```

Model settings: `LLM_MODEL=mistralai/mistral-5-nano`, `LLM_REASONING_EFFORT=low`. Test hooks need `EVAL_HOOKS=1`:

- `POST /api/eval/conversations` with `{"awb", "tms_api_key"}`
- `POST /api/eval/conversations/{id}/messages` with `{"text"}`
