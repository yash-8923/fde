# Architecture

One FastAPI service and Postgres, on Render. No queue, no agent framework. An outside cron is the scheduler.

```mermaid
flowchart LR
  CRON[cron, 1/min] --> TICK[tick]
  CHAT[chat page and eval hooks] --> AGENT[agent]
  CONSOLE[ops console] --> API[api] --> DB[(Postgres)]
  API --> AGENT
  TICK --> AGENT
  TICK --> DB
  AGENT --> READ[understand: rules, then LLM]
  AGENT --> DB
  AGENT --> OUT[outbox] --> TMSC[tms client] --> TMS[(TMS)]
  TICK --> TMSC
  TICK --> OUT
```

| File in `app/` | Job |
|---|---|
| `main.py` | Routes, pages, tick, eval hooks |
| `agent.py` | Conversation state: collect, confirm, write. Reminder, handoff, STOP |
| `understand.py`, `lang.py` | Read the message. Fixed reply templates in 4 languages |
| `outbox.py`, `tms.py` | Idempotent writes, retries, rate limit, pagination |
| `tick.py` | Poll, open chats, remind, retry pending writes |
| `api.py`, `static/` | Customer chat and ops console |
| `db.py`, `schema.sql` | Postgres tables |

## Choices

| Choice | Why | Trade-off |
|---|---|---|
| LLM returns labels, code decides | No false promise, no TMS call by the model | Replies sound plain |
| Rules first | Low cost, predictable | Rules need upkeep |
| Confirm before each scheduling, address, payment or RTO write | Catches misreads | One more message |
| Outbox row and key saved before the write | A retry reuses the key: no double booking | More state |
| Polling | Restart-safe, within 30 requests a minute | New NDRs wait for the next tick |

## Safety

Address, pincode and phone are read by rules. Long numbers and emails are masked before the LLM. STOP opts out in every chat state.

## Eval (G1)

300 sample conversations. `With mistral-5-nano: 300/300`, Rules only: 282/300 (94.0%), replayed. derived from its labels on the 14 messages that rules cannot decide, not a full replay. Rules were written with these samples in view.
