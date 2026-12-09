# Kenari Electronics production planner design

The planner turns the simulator briefing into a dated production and purchasing proposal. It exposes the operational evidence, checks whether the proposal can execute, and lets an approver decide whether to submit that exact revision. The simulator remains the authority for orders, work in progress, inventory, clocks, and costs.

## Users and decisions

| User | Decision supported | Access |
| --- | --- | --- |
| Production planner | Decide what to run, where material will constrain the schedule, and which purchases to propose. | Read the workspace and request a refresh using the planner token. |
| Shift lead or purchasing approver | Assess overtime, expedite premiums, landed spend, uncertain notices, and late risks before committing a plan. | Use the approver token to approve, reject, or reconcile an uncertain write after independent verification. |
| Simulator operator or evaluator | Start the isolated run, control practice scenarios, and collect final KPIs. | Access the simulator directly on its private interface. Practice controls are disabled in an unseen run. |

## Workflow

1. The service reads `/master` and `/briefing`. Master data defines routes, capacity, setup time, the bill of materials, supplier constraints, and the working-day calendar.
2. Inbox extraction turns English and mixed Malay text into typed notices with quoted evidence, source IDs, dates, and known gaps. Current orders are reconciled against the live order book. The run ledger retains relevant facts after the simulator clears the day's inbox.
3. Material planning combines stock, dated receipts, holds, station-level requirements, and forecast demand. Production planning sequences runs using routed work in progress, shared stock, changeovers, capacity, and yield. The resulting station consumption feeds back into purchasing.
4. The joint planner replays the candidate locally and sends a simulator dry run. Receipts, losses, scrap, and cutbacks can change the proposal before publication. The final draft includes cost, risk, and approval reasons.
5. An approver approves or rejects the visible revision. Approval rechecks the briefing and dry-runs the exact payload before writing. Rejection leaves the simulator untouched. The workspace shows the approval and simulator outcome separately.
6. Simulator events refresh the workspace and replace stale candidates. Manual commits advance one working day. Auto commits queue one plan for close, and further same-day revisions are advisory.

## Architecture

```text
Simulator
  /master + /briefing  →  Planner API client
  /events/stream       →  shared replanning coordinator
                              ↓
                           inbox ledger
                              ↓
             material projection ↔ station scheduler
                              ↓
                 local replay → simulator dry run
                              ↓
                    revision and evidence views
                              ↓
          Nuxt service: sign-in, roles, API, live updates, Vue screens
                              ↓
                  approver → commit and journal

Historical orders and supplier receipts → material projection
Optional model provider through LangChain → inbox extraction only
```

The simulator and baseline are separate from the planner service. `planner_client.py` is the HTTP boundary. `inbox_harness.py` owns event extraction and reconciliation. `material_planner.py` and `production_scheduler.py` propose purchases and runs. `joint_planner.py` validates their combined payload. `replan_service.py` owns the event loop and revision lifecycle. `planner_service.py` provides the authenticated engine API, with read models in `planner_view.py` and a SQLite write guard in `commit_journal.py`. `planning_engine.py` runs that API on a loopback port for the Nuxt service.

The Nuxt service in `web/` is the browser-facing layer. Its Nitro server authenticates browser tokens, enforces the approver role, relays the engine's update stream and applies the security headers. It calls the engine with a separate engine credential for each role. Its Vue components render the four planner screens. Planning logic stays in Python because the tested scheduling, purchasing and validation code produced the evaluation results, and a rewrite would invalidate them. Configuration comes from the environment or a git-ignored `.env` file read by python-dotenv and Node.

Scenario JSON is an input to the simulator only during planning. The evaluator may use scenario fixtures to run paired experiments. The planner uses live API responses and historical CSVs. Runtime explanations use validated facts, calculated projections, and observed previews.

## AI and deterministic code

| Task | Method | Why |
| --- | --- | --- |
| Parse inbox notices | Optional schema-constrained language model called through LangChain `ChatOpenAI` with no bound tools, with deterministic English and mixed Malay rules. | Free-form phrasing benefits from a language model. Rules give reproducible coverage and keep the workflow usable during provider failure. Uncorroborated or conflicting claims go to review. |
| Reconcile orders and retain active facts | Deterministic comparison, deduplication, and expiry. | The live order book is authoritative. Replaying a message should preserve the same fact and should not apply another hold or delay. |
| Forecast and purchase | Historical product volume and requested leads, supplier lateness quantiles, dated inventory balances, and constrained quantity and supplier comparisons. | Lead times, units, MOQs, multiples, and cost assumptions stay inspectable. Forecast demand remains separate from firm demand. |
| Schedule and validate | Route-aware deterministic sequencing, exact simulator-style rounding, local resource replay, and dry-run reconciliation. | Capacity, stock, precedence, and overtime require consistent arithmetic. A language model has no tool access and cannot propose or submit a payload directly. |
| Explain the draft | Deterministic statements assembled from facts, planned quantities, and the dry run. | The user can trace estimated and observed values to their sources. A shared inventory shortage signals exposure and does not establish that a particular order will be short of stock. |

The purchase objective weighs shortage exposure, holding, obsolescence, and expedite premium. The joint planner gives ordinary acquisition a small weight because the simulator excludes it from its score. The approval view still shows full landed prices. The rolling schedule is a heuristic for the current day, with a material horizon of up to 21 working days.

## Why the screens are organized this way

| Element | Planner use |
| --- | --- |
| **Header and plan bar** | The day, mode, connection, role, and revision identify which draft is actionable. Approved, rejected, queued, and executed states show where the decision stands. |
| **Materials counters and ledger** | Firm shortages, open orders from suppliers, and proposed buys direct attention to gaps. Search and a shortage filter help procurement find a part quickly. |
| **Material timeline and demand drivers** | Opening stock, receipts, holds, demand, backlog, and closing stock show when a gap appears. The selected date identifies the orders, products, and consuming stations behind that need. |
| **Arrivals and proposed buys** | Promised and estimated dates show where reliance on the PO date would be risky. Quantity, service, and landed cost give the approver the purchase context. Dry-run receipts are identified as observations. |
| **Jobs queue and route chips** | Due dates, rush status, penalty, and stage-by-stage WIP show which jobs can finish or feed a downstream station. Planned good units make the draft's effect visible alongside existing progress. |
| **Jobs risk notes and station sequence** | The risk lists material exposure and unavailable capacity. The sequence gives each station its expected starts, good units, and scrap. |
| **Machines status, remaining time, and outlook** | Today's verified minutes, planned use, remaining capacity, and overtime help allocate work. The projected days distinguish notice estimates and unknown recovery from nominal capacity. |
| **Changes diff and evidence** | Before-and-after runs, purchases, and overtime help isolate the effect of a notice. Evidence quotes, dates, confidence, and missing fields let an approver assess the information behind the proposal. |
| **Approval flags and accepted plan** | Spend and uncertainty flags focus review. The decision history and simulator acceptance show which revision was actually sent and whether it queued or executed. |

## Approval and failure behavior

Only the approver role can submit or reject. Default extra-review flags cover overtime over RM 180, expedite premiums over RM 500, and landed purchases over RM 10,000. Material cutbacks, unresolved operating notices, and unknown repair dates can also trigger review. All drafts still require approval. A same-day change can make a confirmation stale and the service rejects the outdated revision.

One coordinator serializes submissions per simulator. It journals the revision before writing. A stale day or duplicate auto slot triggers a refresh. A timed-out write is never retried automatically. A fresh briefing can show that the day advanced or the slot filled without establishing which write caused it. An approver may clear a still-uncertain write only after independently establishing that it finished without being applied. The simulator day check protects against late commits across days, while the upstream API has no revision token to make the same-day final check and write atomic.

## Security, load, and model harness

| Concern | Implementation and operating boundary |
| --- | --- |
| Credentials and network | Distinct bearer secrets for planners and approvers, from the environment or a git-ignored `.env` file. The Nuxt service holds separate engine credentials, and the engine listens on loopback only. Browser secrets stay in tab memory. Use a private simulator interface, one coordinator per simulator, and TLS in front of any remotely exposed planner service. The upstream simulator has no planner-role authentication. |
| Untrusted messages | Treat inbox text as data. The versioned extraction prompt uses strict structured output, no tools, quoted source evidence, bounded fields, live ID validation, and quantity and date checks. Quarantined instructions are omitted from display. Browser evidence is rendered as text. |
| Availability | Cache master data and run-scoped facts. A one-slot wake queue coalesces events. Generation checks discard stale work. Reconnect refreshes the briefing and may miss notices that cleared while offline because the simulator has no replay. |
| Watchdog and fallback | The optional model gets a 450 ms refresh budget, at most one in-flight request, and a 10-second failure cooldown. The harness uses bounded retries within that budget and falls back to validated rules. If the joint plan cannot validate, the regular-hours fallback holds purchase decisions for review and still requires a clean dry run. |
| Logs and accounting | Operational logs omit credentials, inbox bodies, and provider response contents. Redacted attempt traces carry prompt version and outcome. Provider-reported input, output, and cached-input token counts are logged when returned. The SQLite guard persists pending writes. Workspace decision history is scoped to the run. |

## Evidence and scope

The [evaluation report](../README.md#final-evaluation--9-december-2026) contains paired cost and service KPI results, parsing and explanation audits, latency measurements, and the AI cost estimate. The [setup and demo runbook](runbook.md) describes launch, demonstration, and final KPI capture. Practice and custom results establish performance on those fixtures. An unseen evaluation uses the delivered build without tuning and is recorded separately.
