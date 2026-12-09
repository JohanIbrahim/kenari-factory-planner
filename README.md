# Capstone 3: Material supply and production planning that reacts to change

## Project handoff

- [System design](docs/design.md) covers users, workflow, architecture, decision methods, screen rationale, and security.
- [Setup and demo runbook](docs/runbook.md) covers dependencies, configuration, startup, practice, and the evaluator workflow.
- [Planner screens](docs/screens.md) shows the four browser views from the clean-start practice rehearsal.
- [Evaluation and AI cost](#final-evaluation--9-december-2026) reports baseline comparisons, parsing and explanation audits, latency, and token spend.
- [Nuxt planner service](#nuxt-planner-service) describes the Nuxt web service, the internal Python planning engine, LangChain extraction and `.env` configuration.

### Delivery verification

A fresh source copy passed all 43 tests on Windows with Python 3.14.6, Flask 3.1.3,
and Werkzeug 3.1.9. The isolated environment was installed from PyPI wheels.
The [clean-start rehearsal](evaluation/handoff-rehearsal.json) started the
simulator and planner service as separate processes with `ALLOW_RESET=0`.
All four practice write endpoints returned HTTP 403.

The Day 1 briefing had 22 open orders. Its draft had 34 runs and 32 purchase
lines. The scheduled Day 6 S2 outage removed four proposed S2 runs from the
Day 5 comparison. The revised Day 6 draft had nine runs, eleven purchase lines,
and explanations tied to the three inbox notices. The automated practice
approver submitted that revision and the simulator advanced to Day 7. Practice 1
finished with RM 46,037.32 in simulator cost, 53.1% on time, and 15 open orders.

**Unseen evaluation status** is pending evaluator input. The practice
rehearsal used known data and is recorded separately. No unseen scenario is
included in the handoff.

You are building an AI-assisted planning system for **Kenari Electronics Sdn Bhd**, a fictional contract maker of electronic products (SMT boards, controllers, power modules, meters). There is **no legacy system**: you get a simulator with an API, a few data files and a stream of messages, like a real planning office.

> Everything here is fictional. Days are working days. Costs are in RM.

## 1. The factory

**Six stations** (capacity in minutes per day; setup minutes are charged when a station switches product):

| Station | Name | Min per day | Setup |
| --- | --- | --- | --- |
| S1 | SMT print and place | 480 | 20 |
| S2 | Reflow and AOI | 480 | 15 |
| S3 | Manual insertion | 720 | 10 |
| S4 | Wave solder | 480 | 25 |
| S5 | Test (ICT/FCT) | 720 | 10 |
| S6 | Final assembly and pack | 720 | 10 |

You may buy up to 120 minutes of **overtime** per station per day (RM 3 per minute).

**Ten products**, each using **only some stations** (always in station order). For example SA700 uses S1 and S2 only; RC500 uses S4, S5, S6; GW300 uses all six. The full routing (minutes per unit) and bill of materials (BOM) are in `GET /master`. Each BOM line says at which station the material is consumed.

**Materials and suppliers:** 35 materials. Most can be bought from a local distributor (3 working days, higher price, small minimum order) or an overseas supplier (7 to 15 days, cheaper, large minimum order). You may **expedite** a purchase (arrives in 2 days, price x1.5).

## 2. The problem

A plan made on Monday is wrong by Tuesday. Things that change:

- **New and rush orders** (heavy late penalty), **changed or cancelled orders** (quantity, due date).
- **Machine breakdowns** (full or partial loss of a station, sometimes found out a day late).
- **BOM changes (ECNs):** a component is replaced or its quantity changes from a given day. Old stock may become useless; new parts have long lead times.
- **Supplier delays** (port congestion, truck breakdown) and **quality holds** that remove stock.
- **Yield drops** (more scrap, so more units must be started).

Every day, planners must decide:
1. **What to produce tomorrow** at each station (which orders, how many units, in what order, overtime or not), so that orders with later stations are fed in time and changeovers stay low.
2. **What to buy now** (which material, from which supplier, how much, expedite or not), looking ahead to expected demand and lead times.

When something changes, the plan must be **re-optimised quickly**, and the planner must be able to say **why**.

## 3. What you get

| File or endpoint | What |
| --- | --- |
| `GET /master` | Stations, products, routing, BOM, materials, suppliers, calendar |
| `GET /briefing` | Today's state: open orders with WIP, stock, open purchase orders, station status, last product on each station, **inbox** of messages |
| `POST /plan` | Submit the plan for today (`?dry_run=1` to test without committing) |
| `GET /report` | Cost and KPIs so far |
| `POST /reset` | Restart a practice scenario (`{"scenario": "practice2.json"}`) |
| `scenarios/practice1.json`, `practice2.json` | Practice runs (25 days) with the events used for practice |
| `history/` | 60 days of past orders, supplier promised vs actual lead times, maintenance history |
| `baseline_client.py` | A deliberately weak example client. Beat it |

Not everything arrives as clean data. **The inbox has free-text messages** (WhatsApp, email, alerts, in English with some Malay): breakdown estimates, ECNs, supplier delays, quality holds, customer changes, rush requests. The structured order book is updated automatically, but stations' repair times, ECN details, supplier delays and quality holds are **only in the messages**. Purchase orders keep showing the original promised date even when the supplier has announced a delay.

### Plan format
```json
{ "day": 7,
  "runs": [ {"order": "O0012", "station": "S1", "qty": 200} ],
  "overtime": {"S2": 60},
  "purchases": [ {"material": "IC-WIFI2", "supplier": "PACIFIC-ASIA", "qty": 1000, "expedite": false} ] }
```
Rules the simulator applies: runs execute in station order each day, so units can flow through several stations on the same day. A run is limited by units available from the previous station, by remaining capacity (after setup), and by material in stock; it is cut down, not rejected. Starting more than 115% of an order's quantity at the first station is not allowed. Scrap is about 0.5% (1% at test) unless a yield event is active. Purchases arrive at the start of the day `lead time` days later. Late penalty is charged every day an order is overdue and not complete.

**Score = total cost** (late penalties + overtime + expedite premium + holding + waste on cancelled orders + obsolete stock at the end). Lower is better.

## 4. Your task

Design and build **one system** that, each day (and whenever something changes), reads the briefing and messages and produces a **re-optimised production plan and replenishment plan**, with explanations. You decide how to split the work between an optimiser or rules (code) and AI (language models, forecasting, agents). Justify the split.

Minimum scope:
1. **Understand the changes:** turn the free-text messages into structured facts (which station, how long, which ECN, which supplier window) and handle vague or uncertain ones.
2. **Forecast and replenish:** predict material needs from open orders, expected new orders (use `history/`), BOM changes and supplier reliability; decide what to buy now.
3. **Re-plan production** each day for the stations each product actually uses: sequencing, overtime, changeovers, feeding downstream stations.
4. **Explain** each plan and each change in plain words ("S2 is down for about 2.5 days, so GW300 order O0123 will be late unless ..."), and flag decisions a human should approve.
5. **Replan fast** when a message arrives mid-day. State your target response time and show it.

## 4b. Planner visibility (you build this)

The simulator has **no screens**. A planner cannot run a factory from JSON, so you must decide what to show and build it yourself, in any technology (web page, dashboard, notebook, spreadsheet export). Your view must let a planner see, at a glance and after every change:

1. **Material needs:** what each material is needed for over the coming days, what is in stock, what is on order and when it will really arrive (including supplier delays from the messages), where shortages will happen, and what you have decided to buy.
2. **Job order queue for production:** open orders by due date and priority, how far each has progressed through its stations, which are at risk of being late and why, and what is planned for tomorrow at each station.
3. **Machine running status:** which stations are up, degraded or down, the estimated return to service, the capacity left today and over the next days, and overtime in use.
4. **What changed and why:** new, rush and changed orders, breakdowns, ECNs and supplier delays since the last plan, with the effect on the plan.

Expected behaviour: the view updates when new events arrive, flags decisions that need a human, and lets the planner see the **before and after** of a re-plan. Choose the layout, charts and level of detail yourself, and be ready to explain why a planner needs each element. Include it in your design document and your live demo.

## 5. Also required

- **Security:** access control, secrets, protection against **prompt injection** (messages can contain hostile instructions), validation of every plan before it is sent.
- **Load management:** many planners and many events at once; queueing, caching, timeouts, graceful fallback (for example the baseline rule if the AI is down).
- **AI harness:** prompts, tool calls, structured output with validation, guardrails, retries, tracing, prompt versioning.
- **Evaluation report:** your own tests on practice scenarios (and ones you create), with measures: total cost, on-time %, shortages, correctness of message parsing, replan time, hallucinations; error analysis.
- **Cost estimation per run:** tokens and money for your chosen model(s) per day, per 25-day scenario, and per month in production.

## 6. Hand in
Code, run instructions, design document (users, flow, architecture, AI versus code, human approval), your planner visibility screens (section 4b), security/load/harness notes, evaluation report, cost estimate, and a live run on a scenario you have not seen.

## Time and practice controls

By default the simulator is **manual**: a day advances only when you `POST /plan`. To test your views and planner without waiting, you can let time run by itself and trigger events yourself.

| Setting | How |
| --- | --- |
| Auto clock | env `MODE=auto` and `DAY_SECONDS=<real seconds per simulated day>` (e.g. `1800` = 30 min, `3600` = 1 hour, `5` for fast tests). Minimum 2. |
| Change at runtime | `POST /clock` with `{"mode":"auto","day_seconds":10,"paused":false}`; `GET /clock` shows the day and seconds left |
| Skip the current day | `POST /clock/skip` (runs your submitted plan, or idle if none) |
| Trigger an event now | `POST /inject` with one event (examples below); it appears in the next `/briefing` |
| Live notifications | `GET /events/stream` (server-sent events): `day_started`, `plan_missed`, `event_injected`, `clock`, `reset`. Use it to refresh your own views. |

In auto mode `POST /plan` is stored and runs when the day ends (one plan per day; use `?dry_run=1` to test freely). If no plan arrives, the factory runs idle that day and you pay for it.

Inject examples:
```
{"type":"new_order","order":{"id":"RUSH1","product":"SA700","qty":50,"due":9}}
{"type":"breakdown","station":"S2","loss":{"7":240},"message":{"text":"S2 pump failed","from":"maintenance","channel":"email"}}
```
Other types: `change_order`, `supplier_delay`, `bom_change`, `yield_drop`, `quality_hold`. These controls need `ALLOW_RESET=1` (practice only). The test day runs with them off.

## Quick start
```
pip install flask
python app/server.py            # http://localhost:8090
python baseline_client.py       # in another terminal
```
or `docker compose up --build`.

## Inbox extraction

Create one `InboxHarness` for each simulator run. Feed it each fresh briefing, including
briefings with an empty inbox. Create a new harness after a scenario reset. The ledger lives
in the process for that run.

```python
from inbox_harness import InboxHarness
from planner_client import PlannerClient

client = PlannerClient()
inbox = InboxHarness(client.master(), run_id="practice-session-001")
snapshot = inbox.ingest(client.briefing())
```

- `orders` is the current open-order book. Order notices retain their claims and reconciliation
  results. An absent order may have been cancelled or completed.
- `active` contains usable operating notices for the current or upcoming working days.
  Dates are inclusive. For a supplier notice the window refers to affected arrivals,
  and `eligible_po_ids` identifies the purchase orders already placed at the time of the notice.
  For a quality hold, the window describes when stock is removed.
- `review` contains unresolved or conflicting notices. Explicit corrections supersede earlier
  overlapping notices. A replacement ECN with an unspecified quantity stays in review.
- `facts` retains the complete audit for the run, including past and superseded notices.
  Facts carry source message IDs, verbatim evidence where safe to retain, confidence, and unknown
  fields. Quarantined notices retain their message IDs and omit the hostile text.

Rules run locally by default. To opt into model extraction, import `LangChainExtractor`
from `inbox_harness` and supply `model=LangChainExtractor(os.environ["OPENAI_API_KEY"])`
to `InboxHarness`. The extractor uses LangChain's `ChatOpenAI` with the OpenAI Responses API,
a strict JSON response schema, `store=False`, no bound tools and no LangChain retries. This sends
the inbox message text, calendar, and master catalog labels to OpenAI. The model has no simulator
client, and a reply containing a tool call is rejected. A model-only reading is
retained for review until corroborated by a deterministic reading. Unavailable or invalid model
responses fall back to rules after at most two attempts per message by default, with a
four-second request timeout. INFO traces record the prompt version, a pseudonymous source token,
outcome, and elapsed time. LangChain (`langchain-openai`) is imported only when model
extraction is enabled. [OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs)

Run the fixture and provider contract checks with `python -B -m unittest discover -s tests -v`.

## Material projection and purchasing

```python
from material_planner import MaterialPlanner, StationRun

briefing = client.briefing()
facts = inbox.ingest(briefing)
planner = MaterialPlanner(client.master())
draft = planner.recommend(briefing, facts)
purchase_rows = draft.purchase_payload()
```

`draft.before` and `draft.after` contain daily material balances and dated requirements
by product, station and order. Receipts show the promised, announced and estimated
working days. Start-of-day receipts precede one-time stock holds and consumption.
Firm shortage is calculated with stock reserved for firm demand. Forecast shortage
shows the extra backlog when expected demand is included. Shortages carry forward
until replenished, so a shortage on a later day can include earlier unserved units.

The default horizon is up to 21 working days. Firm requirements use remaining
good units at each station and spread demand around the due date at nominal
station capacity. The projection estimates material needs independently of shared
station scheduling and ordinary yield loss. Forecasts use historical product
volume per working day and historical requested leads for future order arrivals.
Standard PO estimates use the 75th-percentile lateness in comparable supplier
history, with a floor set by announced delays. An open PO past its estimated
date is provisionally moved to the next working day. Expedite uses the master
service terms. Unresolved ECNs stay in review and do not change the BOM.

The purchase draft compares landed cost, estimated shortage exposure, holding
cost and end-of-window stock for phased-out materials. Shortage exposure is a
decision estimate, using order penalties for firm demand and a configurable
fraction of unit cost for forecast backlog. Buying now must improve on waiting
one working day. The draft exposes the cost components of each recommendation.

For production feedback, pass `planned_runs=[StationRun(day, order_id, station, qty, good_qty)]`
to `project` or `recommend`. The draft uses gross run quantity for consumption
and expected good quantity against unplanned requirements. Pass `scheduled_through`
to make the supplied schedule authoritative through that day and move residual
requirements later. Dated material requirements are held at those dates until
the schedule is revised, including work that needs to be moved across an ECN.

Each call returns a complete purchase list for one draft day. Recompute from the
same briefing to replace a draft, or pass its purchases as same-day reservations
with `draft_purchases=draft.purchases`. Existing reservations are included in the
projection and their supplier/service slots are protected from duplicate orders.
After a commit, read the fresh briefing for open POs.

## Rolling joint plan

```python
from joint_planner import JointPlanner

joint = JointPlanner(client)
candidate = joint.prepare_current(inbox)
plan = candidate.plan
explanation = candidate.explanation
```

`plan` contains `day`, `runs`, `overtime`, and `purchases`. The scheduler works
in station order so good units can feed later stations the same day. Already
processed units reduce the work at each station. The local replay debits shared
stock and changeover time in execution order. Overtime trials target near-due
orders and compare penalty exposure and progress with the overtime cost.

Today's scheduled gross and good units feed the rolling purchase projection.
The joint planner defaults to a 2% weight on ordinary acquisition cost and a
2.5% daily forecast-shortage weight. The simulator charges the full expedite
premium and excludes ordinary acquisition from its score. The explanation
still shows full landed prices for approval.

Preparing a candidate runs local checks and a simulator preview. Confirmed
receipts, holds, capacity and yields can revise that candidate. The planner
inspects warnings, cutbacks, purchase quantities and promised arrival dates.
Each new preparation starts with the current briefing and facts. Pass an
earlier candidate as `previous` to explain changes to production and purchases.

`candidate.explanation` includes run and purchase reasons, late risks, and
approval flags. The default cost thresholds are RM 180 for overtime, RM 500
for expedite premiums, and RM 10,000 for landed purchases. Supply
`ApprovalThresholds` to change them. Material cutbacks, unresolved notices
and unknown repair dates can also require review.

`joint.submit(candidate)` checks that the briefing still matches and repeats
the dry run for the exact payload before committing. Once a human has approved
a flagged candidate, pass `approved=True`. A changed briefing or dry-run result
requires a fresh candidate. The simulator enforces the day on commit. It has
no state revision token to make that final check atomic with same-day updates.

## Event-driven planner service

The [Nuxt planner service](#nuxt-planner-service) is the browser-facing service. It runs this
coordinator through `planning_engine.py` on a loopback port. The standalone Flask service below
remains available for the evaluation scripts and the automated handoff rehearsal.

Run `python -B planner_service.py` alongside the simulator. Set distinct
`PLANNER_TOKEN` and `APPROVER_TOKEN` bearer secrets of at least 32 characters
in the service environment. Defaults are `SIMULATOR_URL=http://127.0.0.1:8090`,
`PLANNER_BIND=127.0.0.1`, and `PLANNER_PORT=8091`. Use one coordinator per
simulator, keep the simulator on a private network, and terminate TLS in front
of the planner service when exposing it remotely.

| Endpoint | Access and behavior |
| --- | --- |
| `GET /draft` | Either role. Returns the current revision, plan, explanations, and submission status. |
| `GET /metrics` | Either role. Returns recent event-to-draft latency and queue counters. |
| `POST /refresh` | Either role. Queues a fresh briefing read. |
| `POST /commit` | Approver only. Send `{"revision":"<current revision>"}`. The request approves that exact draft. |
| `POST /resolve-commit` | Approver only. Send the uncertain revision and `"outcome":"not_applied"` after independently confirming that the write finished without being applied. |

Send the token in the `Authorization: Bearer` header. The service consumes one
SSE connection and refreshes from `/briefing` after a reconnect. A single-slot
wake queue coalesces event bursts. New events invalidate the visible revision
while a new draft is checked. Master data and parsed facts are cached for the
run and refreshed after a detected reset. The simulator has no SSE replay or
run revision, so a reconnect can recover current state but cannot reconstruct
inbox messages that cleared while disconnected.

An approved manual commit advances the day immediately. An auto commit queues
one plan for close. Later same-day events produce an advisory revision with
submission disabled. Stale-day or duplicate responses trigger a fresh
briefing. An ambiguous write is recorded in `PLANNER_STATE_DB` (default
`planner-state.sqlite3`) and is never retried automatically. Use a persistent
database path and the same simulator URL for the write guard. If the next
briefing shows that the day advanced or the auto slot was taken, the service
reports closure with the original write's attribution unconfirmed.

Rules are the default. Set `PLANNER_ENABLE_MODEL=1` and `OPENAI_API_KEY` to
enable optional extraction for inbox text. The model gets up to 450 ms per
refresh and provider failures open a 10-second cooldown. If the joint
candidate fails validation, the service attempts a regular-hours schedule
with purchases held for review. That fallback must pass local validation and
dry-run checks before publication. Logs omit bearer tokens, raw inbox text,
provider response details, and request bodies.

The local event-to-visible-draft target is **p95 ≤ 1,500 ms**. Run
`python -B -m evaluation.replan_benchmark` for the loopback verification.
The benchmark measures from just before an injected change to an authenticated
reader seeing the revised draft. Burst timing includes all ten writes in a
burst. Concurrent timing waits for all 12 readers to see the same revision.

## Live planner workspace

Open the planner service root at `http://127.0.0.1:8091/` and sign in with
one of the configured tokens. The browser keeps the token in memory for the
open tab. The workspace refreshes over the authenticated `/updates` SSE feed.

- **Materials** shows daily balances, demand drivers, PO promises and estimated
  arrivals, projected shortages, and proposed purchases.
- **Jobs** shows priority, due dates, routed WIP, late-risk reasons, and the
  proposed run sequence at each station.
- **Machines** shows the dry-run capacity for today, remaining minutes,
  overtime, and the operating outlook from validated notices. Future
  capacity stays unknown when the evidence has no recovery estimate.
- **Changes** shows source evidence, the previous and current plans side by
  side, approval flags, and a decision history for the current run.

Approvers can approve and submit the exact visible draft or reject it without
writing to the simulator. A rejected draft remains blocked on an unchanged
briefing. A new simulator event invalidates open confirmation dialogs and a
stale request returns HTTP 409. The workspace distinguishes the approver’s
decision from a confirmed manual execution or an accepted auto plan queued for
close. The last simulator acceptance is shown separately in Changes.

## Nuxt planner service

The planner service runs on [Nuxt 4](https://nuxt.com/) with a Python planning engine behind it.

```text
Browser ───────────────────────────▶ Nuxt service (web/, port 8091; add TLS in front if remote)
                                        • Vue screens: Materials, Jobs, Machines, Changes
                                        • sign-in, roles, approver-only actions, security headers
                                        • /api/* routes and the live /api/updates stream
                                                │ loopback only, engine credential per role
                                                ▼
                                      Python planning engine (planning_engine.py, port 8092)
                                        • replanning coordinator, inbox ledger, LangChain extraction
                                        • material, production and joint planners, commit journal
                                                │
                                                ▼
                                      Simulator (app/server.py, port 8090, unchanged)
```

The Nuxt server checks the browser token and its role, then calls the engine with a separate
engine credential for that role. Browser tokens are not accepted by the engine and engine
tokens are not accepted by Nuxt. The engine refuses to listen on a non-loopback address. The
planning, purchasing, scheduling and validation code is the same Python code that produced the
evaluation results.

| Route | Access and behavior |
| --- | --- |
| `GET /` | The planner workspace. The page lists the hash of each inline script in its Content Security Policy. |
| `GET /api/workspace`, `GET /api/draft`, `GET /api/metrics` | Either role. Read models from the engine. |
| `GET /api/updates` | Either role. Server-sent events relayed from the engine. The browser reads it with `fetch`, so the token stays in a header. |
| `POST /api/refresh` | Either role. Queues a fresh briefing read. |
| `POST /api/commit`, `/api/reject`, `/api/resolve-commit` | Approver only. Same bodies as the engine endpoints above. Planner tokens receive HTTP 403. |

### Configuration with .env

Copy [.env.example](.env.example) to `.env` in the project folder and fill in four distinct
secrets of at least 32 characters. `planning_engine.py` reads `.env` with python-dotenv, and
`npm start` reads it with Node's `--env-file-if-exists`. A variable already set in the shell
wins over the file. `.env` is listed in `.gitignore`. The simulator does not read `.env`.

| Variable | Used by | Purpose |
| --- | --- | --- |
| `PLANNER_TOKEN`, `APPROVER_TOKEN` | Nuxt | Browser sign-in tokens for the two roles. |
| `ENGINE_PLANNER_TOKEN`, `ENGINE_APPROVER_TOKEN` | Nuxt and engine | Internal credentials between Nuxt and the engine. |
| `PLANNER_BIND`, `PLANNER_PORT` | Nuxt | Public listen address. Default `127.0.0.1:8091`. |
| `ENGINE_URL` | Nuxt and engine | Loopback engine address. Default `http://127.0.0.1:8092`. |
| `SIMULATOR_URL`, `PLANNER_STATE_DB` | Engine | Simulator address and submission journal. |
| `PLANNER_ENABLE_MODEL`, `OPENAI_API_KEY`, `PLANNER_MODEL` | Engine | Optional LangChain extraction. Off by default. |

### Build and run

Node.js 22.9 or newer is required. From the project folder:

```text
python -m pip install -r requirements.txt
cd web
npm install
npm run build
```

Start the simulator as before, then the engine from the project folder and the web service
from `web/`, each in its own terminal:

```text
python -B planning_engine.py
npm start
```

Open `http://127.0.0.1:8091/`. The [runbook](docs/runbook.md#nuxt-service-from-command-prompt)
has the Command Prompt steps. Run the web service checks with `npm test` in `web/`.

### Verification on this build

On 9 December 2026 the Nuxt build passed 47 Python tests and 4 Node tests. A loopback
end-to-end check on Practice 1 passed 26 of 26 checks covering roles, approver-only actions,
oversized requests, stale revisions, security headers, the page policy, the update stream,
rejection, approval and log redaction. One injected S2 breakdown became visible as a revised
draft in 395 ms. That is a single observation. The latency benchmark and the evaluation tables
were measured with the Flask service and have not been rerun on the Nuxt service.

## Final evaluation · 9 December 2026

The unchanged baseline and planner each started on a fresh manual simulator for
[Practice 1](scenarios/practice1.json), [Practice 2](scenarios/practice2.json), and the
[custom disruption scenario](scenarios/evaluation-custom.json). Each run executed 25 working
days. The evaluation granted approval to checked planner drafts, verified that each committed
result matched its dry run, and used `/report` for cost and KPI totals. The custom case
combines a delay, staged equipment failure, hold, rush work, cancellation, ECN, and yield drop.
Scenario files supply the simulator and evaluation. The planner uses live APIs and history.

| Scenario | Policy | Total RM | Late penalty | Overtime | Expedite | Holding | Waste | Obsolete | On time | Shortage events / units |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Practice 1 | Baseline | 60,669.20 | 59,050.00 | 0 | 0 | 1,619.20 | 0 | 0 | 32.8% | 18 / 2,711 |
| Practice 1 | Planner | 46,037.32 | 37,000.00 | 450.00 | 6,510.00 | 2,077.32 | 0 | 0 | 53.1% | 0 / 0 |
| Practice 2 | Baseline | 63,309.82 | 62,250.00 | 0 | 0 | 1,059.82 | 0 | 0 | 61.3% | 2 / 153 |
| Practice 2 | Planner | 50,291.62 | 32,400.00 | 0 | 16,240.00 | 1,651.62 | 0 | 0 | 61.3% | 0 / 0 |
| Custom | Baseline | 18,235.74 | 17,730.00 | 0 | 0 | 505.74 | 0 | 0 | 61.5% | 18 / 4,224 |
| Custom | Planner | 17,176.73 | 3,300.00 | 0 | 4,799.00 | 2,257.73 | 6,820.00 | 0 | 83.3% | 0 / 0 |

The planner lowered simulator cost by 24.12%, 20.56%, and 5.81%, respectively.
Practice 2 finished with 16 open orders versus 14 for the baseline. In the custom case
the baseline completed the order before its cancellation. The planner's cancellation changed
the on-time denominator from 13 to 12, and its in-progress work incurred RM 6,820 in waste.
The simulator counts a shortage only when a requested production run is curtailed by material.
Zero recorded shortages can coexist with open orders or material-constrained work left out of a draft.

### Parsing and explanations

[Pre-fix results](evaluation/pre-fix-results.json) and [final results](evaluation/final-results.json)
retain the labeled errors, raw simulator reports and cost inputs. The first audit found
38 exact matches in 44 live notices. Five audited fields asserted unsupported facts and two
expected dates were missing. The evaluator corrected JSON encoding of two custom date ranges.
The parser now abstains on an explicitly negated cancellation, leaves a staged loss with
uncertain recovery in review, and preserves the six-hour loss reported for one tester
without marking its whole station down.

The first explanation audit flagged 665 statements for attributing a shared material shortage
to a particular order. Explanations now identify the material shared by that order and the
inventory projection. Six additional purchase flags came from pairing unsorted decisions with
sorted API rows in the audit. The corrected audit pairs by material, supplier and service.

The final audit matched 44/44 live notices and 22/22 labeled fixtures across 337 audited fields.
It found zero unsupported entries among 4,991 audited deterministic statements covering runs,
overtime, purchases, late risks and plan changes. The audit covers labeled fields and checks
claims against live inputs, dry-run outputs and projected quantities. It does not validate
future predictions or constitute a live model accuracy test.

### AI tokens and spend

The rule-based runs made zero provider calls and incurred zero AI spend. Forty-four repeated
inbox reads hit the local fact cache in the evaluation replay. Live provider responses now
log reported input, output and cached-input tokens, including when a returned response fails
validation. Requests without reported usage are logged separately. The existing extraction
trace records retry attempts.

The offline estimate tokenizes the prompt, exact input JSON and structured schema with
`o200k_base`, adds 24 framing tokens per request, and uses rule-generated JSON as the
output-size proxy. It replayed 43 eligible notices with 104,701 input and 3,415 output tokens
before adding a 5% allowance for completed retries. The base estimate takes no provider
cache discount. The model card lists the configured GPT-4o mini tier at USD 0.15 input,
USD 0.075 cached input and USD 0.60 output per million tokens on 9 December 2026 and marks
it deprecated. The conversion uses the 8 December 2026 BNM reference rate of RM 4.1616 per USD.
[OpenAI model pricing](https://developers.openai.com/api/docs/models/gpt-4o-mini)
[BNM reference rate](https://financialmarkets.bnm.gov.my/data-download-exchange-rates)

| Period at observed volume | Input tokens | Output tokens | Estimated USD | Estimated RM |
| --- | ---: | ---: | ---: | ---: |
| Planning day | 1,466 | 48 | 0.000249 | 0.00103 |
| 25 working days | 36,645 | 1,195 | 0.00621 | 0.02586 |
| Production month of 22 working days | 32,248 | 1,052 | 0.00547 | 0.02276 |

At ten eligible messages per working day the estimate is RM 0.397 per production month.
Fifty percent cached input would reduce the observed-volume month to RM 0.01772. These
exclude infrastructure and taxes. No live provider quality, cache hit rate, or invoice
was measured.

### Reproduce

With the optional `tiktoken` package and its public tokenizer data available, run
`python -B -m evaluation.run_evaluation --output evaluation/final-results.json`.
Run `python -B -m evaluation.replan_benchmark` separately for the local 1,500 ms p95
event-to-visible-draft test. The final benchmark had ten samples per workload. Its p95 was
1,424 ms for bursts of ten events, 842 ms with twelve concurrent planners, and 1,146 ms with
a simulated model timeout and fallback. The burst result was 76 ms below target. The preserved result is in
[latency-results.json](evaluation/latency-results.json).
