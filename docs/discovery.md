# Discovery note: Dellivery NDR Rescue

**Goal:** turn a failed delivery into a successful re-attempt, through chat in the customer's language.

## Problem and today's process

- Dellivery ships for 2,000 D2C brands. About **18% of COD orders fail** on the first attempt.
- Each return to origin (RTO) costs the brand **₹150 to ₹200**.
- Today: the TMS raises a non-delivery report (NDR), ops staff call the customer, then update the TMS by hand.

## Users

- **Customer:** fixes the delivery in English, Hinglish, Hindi or Tamil.
- **Ops agent:** takes over hard cases from the console.
- **Ops head:** sees metrics, timelines and each TMS write.
- **Brand:** gets fewer returns and safe messages.

## Success metrics

- **RTO rate:** returns ÷ NDRs, compared with a holdout group.
- **Re-attempt success:** delivered re-attempts ÷ scheduled re-attempts.
- **Rescued %:** fixes accepted by the TMS ÷ contacted (early signal, in console).
- **Wrong-action rate:** wrong TMS writes ÷ all writes (safety gate).
- **Handoff rate** and **time to resolve:** ops workload and speed.

## Scope

- **In:** TMS polling and safe write-back, new slot, address with pincode check, landmark, prepaid, RTO, one reminder, STOP, web chat, ops console.
- **Later:** real WhatsApp, voice calls, per-brand configuration, role-based login.

## Scoping trade-offs

- **Web chat:** full flow testable in five days; real reply rates need a WhatsApp pilot.
- **Polling:** simple and restart-safe within 30 requests a minute; new NDRs wait for the next cron run.
- **Rules first, LLM second:** low cost and predictable; rules need upkeep.
- **Confirm before each write:** catches misread messages; adds one customer message.
- **Fixed reply templates:** no refund or discount promises; less flexible tone.

## Risks and controls

- **Misread message:** summary and YES before write; unclear twice goes to a person.
- **Lost TMS response:** write saved first, same idempotency key on retry (tested with a fake TMS).
- **TMS errors and rate limit:** retry with backoff; limit of 28 requests a minute.
- **Personal data:** rules read address, pincode and phone; digits and emails masked before the LLM. Next: name masking.
- **Open console:** sandbox data only; real data needs a mandatory login.
- **Shared phones:** STOP applies per shipment; production can set it per phone.
- **To confirm:** Sunday delivery rule, Hindi and Tamil wording.

## Week 1 of a real rollout

- Start with **one or two brands**; hold out **10 to 20%** of NDRs.
- Read each wrong or handed-off chat daily.
- Measure wrong actions, reply rate, delivery success, opt-outs and cost per rescue.
- Expand only with **zero wrong actions** and **handoff below 15%**.
