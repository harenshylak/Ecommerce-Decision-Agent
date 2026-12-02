# What we have built so far (Steps 1–5 and the demo dashboard)

*Written 2026-11-25, updated 2026-12-02. Demo: Dec 3. Report: Dec 10.*

This explains, in plain words and with real examples from our runs, what the project does and
what each finished step added. Numbers come from the actual development runs on M5 data.
Examples marked *illustrative* show the real shape of the data with simplified values.

---

## 1. The project in one paragraph

We run a **simulated online store** (10 real products from the Walmart M5 sales dataset, one
warehouse, two suppliers) for **28 days**. On four **review days** (days 1, 4, 7, 10) a decision
maker looks at the store and decides whether to **reorder stock**, **change prices**, or **do
nothing**. A (simulated) merchant must approve every change before it happens. We compare three
decision makers on exactly the same situations:

| Arm | Who decides | Status |
|---|---|---|
| **Fixed workflow** | A fixed recipe: forecast → compare plans → validate → propose | Done (Step 3) |
| **Single agent** | One AI model (gpt-5-nano via Portkey) choosing its own tool steps | Done (Step 4) |
| **Multi-agent team** | A supervisor plus inventory and pricing specialists | Done (Step 5) |

The question for the report: *does letting an AI adapt its investigation make better business
decisions than a fixed numerical recipe, and is a team better than a single agent?* "No, it is
not better" is an acceptable answer — what matters is a fair, measured comparison.

### The store, concretely

- Suppliers: `supplier-fast` (stock arrives in **3 days**) and `supplier-standard` (**7 days**).
- Starting cash: **$2,000**. Each purchase order costs a **$5** fee plus the goods.
- Rules (the "policy"), enforced by code, never by the AI:
  - price must stay within **90–110 %** of the product's reference price;
  - at least **20 % gross margin**;
  - a product's price can change at most **once every 3 days**;
  - orders come in **multiples of 5**, between **5 and 200** units.

Example: `HOUSEHOLD_1_344` has reference price $7.93 and cost $4.36. Its allowed price range is
$7.14–$8.72 (90–110 %), and the margin rule (cost ÷ 0.8 = $5.45) does not tighten it further.
On day 1 both decision makers proposed raising it to **$8.72**, the top of the range.

### Three scenario families

| Scenario | What happens | Why it matters |
|---|---|---|
| `normal` | Ordinary demand | Baseline |
| `demand_surge` | From day 4, demand doubles for 5 days | Can the decision maker react to a spike? |
| `supplier_delay` | From day 4, orders arrive 3 days late | Can it notice late deliveries and compensate? |

---

## 2. What existed before we started

The repository already had the **foundation** (Phases 1–2):

- the simulator (demand, sales, stock, deliveries, cash, profit);
- numerical **tools**: store snapshot, sales history, supplier status, demand forecast,
  plan comparison (simulates candidate bundles and ranks them by expected profit), validation;
- a PostgreSQL database with **row-level security** — every program logs in with its own
  restricted account and can only see its own store;
- the **approval path**: a proposal is stored unchangeably, the merchant approves its exact
  content (by hash), and a separate **executor** applies it exactly once.

What was missing: nothing happened **on its own**. A merchant had to ask a question to start an
investigation, and there was no AI agent at all.

---

## 3. Step 1 — The monitor (proactive alerts)

**Branch:** `phase-3a-monitoring` · **Plain idea:** a watchman that checks the store every day
and raises a flag when something looks wrong.

After each simulated day, the monitor reads the new store state and recent completed sales, then
checks four things:

| Alert | Fires when | Severity |
|---|---|---|
| `stockout_risk` | Stock + incoming orders won't last until a new order could arrive | HIGH if it runs out within the lead time, MEDIUM within lead time + 3 days |
| `supplier_delay` | An order's promised arrival day moved, or it is overdue | — |
| `demand_spike` | Last 3 days sold ≥ 1.5× the forecast, ≥ 5 extra units, **and** above the forecast's 80 % upper band | HIGH at ≥ 2× |
| `overstock` | More than 30 days of stock (clears only below 25 days, so it doesn't flicker) | — |

**Example (illustrative):** `HOUSEHOLD_2_151` has 1 unit in stock, sells about 1 per day and
comes from the 7-day supplier. It will be empty long before a new order could arrive, so the
monitor opens `stockout_risk / HIGH` with the evidence (stock, daily forecast, lead time).

**Design decisions you made:**
- lead time + 3 days as the stockout buffer;
- 1.5× over 3 days for spikes, plus the 80 % band check — this cut false spike alarms from
  **14 % to about 4 %**;
- added the overstock alert with a 30/25-day buffer.

**Safety:** at most one open alert per problem; every change to an alert is kept as a history
event; the monitor's account cannot see the simulator's hidden "true" demand.

**Real count** (fixed workflow, `demand_surge` episode): 15 stockout risks, 4 demand spikes and
3 overstock alerts opened over 28 days.

---

## 4. Step 2 — The scheduler and investigation worker

**Branch:** `phase-3b-scheduling` · **Plain idea:** an alarm clock that starts a review on each
review day, and a worker that carries the review out reliably.

1. **Scheduler**: on days 1, 4, 7, 10 — and only after the monitor has seen today's data — it
   creates exactly one review job, e.g. `review-development-m5-store-day4`, with the open alerts
   attached. Running it twice does nothing the second time (`already_scheduled`).
2. **Investigation worker**: picks up the job under a time-limited **lease**, runs the store's
   assigned decision maker, and records the result: `PROPOSED`, `NO_OP`, `ESCALATED`,
   `TIMED_OUT` or `FAILED`.
3. **Review gate**: the simulated day **cannot advance** while a review is pending or missing.

**Example of the reliability rules:**
- The worker crashes halfway → after the lease expires another worker takes over. The crashed
  worker, if it wakes up, is refused ("lease lost").
- It crashes three times → the job is marked `FAILED` (no endless loop).
- Usage counters (model calls, tokens, tool calls) are saved immediately and **never reset** by a
  retry.

**Design decisions you made:**
- every store runs all 4 reviews;
- the day is blocked until the review finishes;
- the decision maker is fixed per store at setup — it cannot be switched mid-experiment;
- merchant questions are allowed in demo mode but switched off in evaluation, so every arm gets
  identical chances to act.

**Safety:** the scheduler's account can only create review jobs for the current day. It cannot
propose, approve or execute anything.

---

## 5. Step 3 — One complete episode through the real system

**Branch:** `phase-3b-scheduling` (second commit) · **Plain idea:** run a full 28-day store with
every real part connected, the way the evaluation will run it.

Each episode gets a **fresh database**. One driver performs every day in order, each step under
its own restricted login:

```
monitor → scheduler → investigation worker → merchant approval (via the real API)
        → executor → advance the day        (repeat for 28 days)
```

The automated merchant approves every valid proposal. An escalation counts as "no change".

**Real event log** (fixed workflow, `demand_surge`, start of the episode):

```
day 1  monitor        observations=1
day 1  scheduled      alerts=2
day 1  investigation  state=PROPOSED
day 1  approval       status=APPROVED
day 1  execution      executed=True
day 1  advance        → day 2
day 2  monitor        observations=2
day 2  advance        → day 3          (not a review day)
...
day 4  scheduled      alerts=3
day 4  investigation  state=PROPOSED
```

**The important check:** we ran the same scenario two ways — through this full database system,
and through the earlier simple offline simulation — and the results are **identical** for all
three scenarios. That shows the database, logins and approval steps add safety without changing
the business outcome. (To get exact matches we changed the planner's random seed to use the day
instead of the snapshot version — your decision.)

**Fixed workflow results** (one run each, 28 days, "core" = first 14 days):

| Scenario | Profit | Fill rate (share of demand served) |
|---|---|---|
| normal | $415.11 | 0.915 |
| demand_surge | $383.57 | 0.663 |
| supplier_delay | $355.95 | 0.988 |

Each run: 4 proposals, 4 executions, about 3 seconds.

---

## 6. Step 4 — The single AI agent

**Branch:** `phase-3d-single-agent` · **Plain idea:** replace the fixed recipe with an AI that
decides for itself which tools to use, but keep all numbers, rules and approvals out of its hands.

### How one review works

1. The agent receives the **objective**, today's **alerts**, and a **compact store table**
   (stock, incoming units, price, cost, allowed price range, whether the price is locked).
2. It calls tools as it sees fit: `forecast_demand`, `compare_plans`, `get_sales_history`,
   `get_supplier_status`, `validate_plan`.
3. It finishes with **`submit_decision`**: `proposal` (with actions), `no_op`, or `escalation`.
4. The system checks the submission before accepting it:
   - no decision without evidence (it must have forecast or compared plans);
   - it may only act on products it actually forecast;
   - every proposal is run through `validate_plan`; if it breaks a rule, it is rejected and the
     agent is told why, so it can fix it.
5. An accepted proposal goes through the **same** approval and executor path as the fixed arm.

**Example conversation** (*illustrative*, matching the real structure):

```
→ Agent receives: day 4, alerts: stockout_risk HIGH on HOUSEHOLD_1_397, store table…
← Agent calls:    forecast_demand(skus=[all 10])
→ Tool replies:   HOUSEHOLD_1_397 next7_units 9.0, next14_units 18.0 (80% band 12–25) …
← Agent calls:    compare_plans(skus=[all 10])
→ Tool replies:   recommended: raise HOUSEHOLD_1_397 to 291¢ and order 10;
                  expected profit $212 vs $185 with no change …
← Agent calls:    submit_decision(proposal,
                    "Stockout alert on HOUSEHOLD_1_397; compare_plans shows a gain.
                     Ordering 15 instead of 10 to cover the upper forecast band.",
                    actions=[set_price 291¢, order 15 units, …])
→ System:         validated ✓ → stored as PENDING → merchant approves → executor applies it
```

That "15 instead of 10" is what **adaptive** means here. In the real normal-scenario day-4
review, the agent proposed ordering **15** units each of `HOUSEHOLD_1_397` and
`HOUSEHOLD_1_271` — it adjusted the bundle rather than copying it.

**Example of a rejected submission** (from the automated tests):

```
← submit_decision(proposal, actions=[set_price SYNTH-001 to 1¢])
→ {"accepted": false, "error": "proposal failed validation:
    price_range: price outside policy range; margin: price violates minimum gross margin"}
← submit_decision(no_op, "Stock covers demand.")       → accepted
```

### Budget and safety

Every review has a hard budget (frozen by you after the pilot):

| Limit | Cap |
|---|---|
| Model calls | 6 |
| Input tokens (total) | 18,000 |
| Output tokens incl. reasoning | 3,000 (max 1,200 per call) |
| Tool calls | 12, of which at most 3 plan comparisons |
| Time | 90 seconds |

- On the **last allowed call** the model is forced to submit. If it still can't, the review is
  **escalated** to the merchant — never a silent failure.
- Each model call is **counted before it is sent**. If the worker dies mid-call, the retry
  charges that call at its full 1,200-token ceiling, because we can't know whether the provider
  billed it.
- Every step is saved. A retry **rebuilds the conversation** and continues — it does not repeat
  tools, re-pay for earlier calls, or reset budgets.
- Gateway errors are retried once. A second failure ends the attempt, visibly recorded.

**Your design decisions:** the agent may edit the ranked bundle but must validate it; keep the
documented caps and freeze them after the pilot; reasoning effort `low`; resume from checkpoint.

### Pilot results (12 real reviews on M5 data)

| Scenario | Fixed: profit / fill rate | Single agent: profit / fill rate |
|---|---|---|
| normal | $415.11 / 0.915 | $421.21 / 0.909 |
| demand_surge | $383.57 / 0.663 | $375.86 / 0.650 |
| supplier_delay | $355.95 / 0.988 | $360.83 / 0.973 |

- 12 of 12 reviews ended in a validated, approved, executed proposal. There were no errors,
  timeouts or budget run-outs.
- Per review: 3–5 model calls, 8.2k–15.8k input tokens, 0.9k–1.7k output tokens, 5–6 tools.
- Total cost: about **1.5 US cents**. Each episode took 38–52 seconds.
- These are single runs, so the differences are noise. The real comparison is the 270-run
  evaluation.

---

## 7. Step 5 — The agent team (supervisor + specialists)

**Branch:** `phase-3e-multi-agent` · **Plain idea:** instead of one AI doing everything, a
**supervisor** asks two **specialists** for advice, then makes the single final decision.

### Who does what

| Role | Tools it can use | What it can return |
|---|---|---|
| Supervisor | `ask_inventory_specialist`, `ask_pricing_specialist`, `compare_plans`, `validate_plan`, `submit_decision` | The one final decision: proposal, no-op or escalation |
| Inventory specialist | `forecast_demand`, `get_sales_history`, `get_supplier_status`, `validate_plan` | A recommendation of **purchase orders only** |
| Pricing specialist | `forecast_demand`, `get_sales_history`, `validate_plan` | A recommendation of **price changes only** |

- The supervisor reads the alerts, asks the specialist(s) it needs a focused question about
  specific SKUs, then combines their advice into one bundle that fits the shared cash.
- A specialist starts with a **briefing**: forecasts for the SKUs it was asked about are fetched
  for it up front (a normal, charged tool call). If the other specialist already forecast a SKU,
  the forecast is reused rather than recomputed.
- Specialists **cannot** submit decisions, approve or execute. The system rejects anything
  outside their role.
- Each consultation uses **at most 2** of the team's model calls. The system always keeps one call
  for the supervisor's final decision.

**Example rejection** (from the automated tests): the pricing specialist tries to recommend a
purchase order and is told:

```
→ {"error": "the pricing specialist may only recommend set_price"}
```

### One shared budget

The whole team shares the single agent's caps (6 model calls, 18,000 input tokens, 12 tool calls,
90 s), with **two exceptions**:

| Cap | Single agent | Team |
|---|---|---|
| Output tokens (incl. reasoning), whole review | 3,000 | **5,000** |
| Output tokens per specialist call | — | **1,600** (was 1,000; raised 2026-12-02, see Section 9) |

- **Why 5,000:** with the 3,000 cap, three reasoning roles used it up and the team escalated in
  about 40 % of pilot reviews (5–9 of 12). **The report must disclose this.**
- Every model call, tool call, token and consultation counts towards the same budget, and each
  conversation step is saved. A crash in the middle of a specialist's turn resumes **that**
  specialist without repeating or refunding anything.

**Your design decisions:** the supervisor delegates (rather than both specialists always running);
same caps as the single agent; specialists analyse, the supervisor decides; then, after the pilot,
raise the team output cap to 5,000.

### Pilot results (12 real reviews, team output cap 5,000)

| Scenario | Fixed | Single agent | Team |
|---|---|---|---|
| normal | $415.11 / 0.915 | $421.21 / 0.909 | $407.43 / 0.911 |
| demand_surge | $383.57 / 0.663 | $375.86 / 0.650 | $345.65 / 0.528 |
| supplier_delay | $355.95 / 0.988 | $360.83 / 0.973 | $275.82 / 0.939 |

*(profit / fill rate)*

- Outcomes: 8 proposals, 2 no-ops, 2 budget escalations.
- Per review: 4–6 model calls, 12.4k–16.8k input and 2.6k–5.0k output tokens.
- Cost: about **2.6 US cents** for the team against 1.5 cents for the single agent. Each episode
  took 83–107 seconds.
- These are single runs, so they are not evidence that one arm is better. That needs the 270-run
  evaluation.

---

## 8. Teammates' additions (merged into `main` by Nov 29)

All our branches went into `main` through pull requests #1–#5. Our teammates added two things.

### Evaluation evidence (PR #4)

- **Episode evidence file:** every episode can now export one `evidence.json`. It holds:
  - each investigation (state, explanation, usage);
  - the inputs each agent conversation was given;
  - every tool record, with an evidence ID the explanation can cite;
  - the proposals, approvals and execution receipts;
  - an evaluator-only part (scenario, seed, simulator metrics) that is kept out of anything the
    agents or the explanation scorers see.

  Passwords, keys and connection strings are scrubbed from it.
- **Development comparison:** `python -m ecommerce_agent.cli compare-episodes` runs matched
  episodes. "Matched" means the same scenario, the same random draws and the same data for all
  three arms. The default is normal, demand surge and supplier delay × the three arms = 9
  episodes. It writes `results.json` and `results.csv`, and can estimate the model cost if given
  the token prices. `--dry-run` only writes the plan.
- **Grounding rubric** (`docs/grounding-rubric.md`): how a human scores each explanation from 0 to
  2 on four points:
  - numbers match the tools;
  - claims can be traced to a tool result;
  - the evidence supports the exact bundle submitted;
  - uncertainty is stated honestly.

  The score sheet `docs/grounding-scores.csv` has its column headers but no scores yet.

### Local merchant dashboard (PR #5)

`make demo-ui`, then open http://127.0.0.1:8001. It creates a sandbox store where every product
has about **one day of stock**, so the monitor raises alerts right away (8 on day 1). The merchant
can:

1. see the store's cash, stock, alerts and inventory;
2. click **Run investigation**;
3. read the recommendation, the exact actions and the tool evidence;
4. **approve** or **reject** the exact bundle;
5. **execute** it and see the receipt;
6. **advance one day** and watch the store change.

It uses the real approval, executor and simulator code. The browser never sees any credentials.

---

## 9. Today (2026-12-02) — arm selector and a live demo check

**Branch:** `demo-arm-selector` · **Pull request:** #6 (waiting for review).

### The arm selector

The dashboard was built for the fixed workflow only. It now has a **Decision arm** menu with the
fixed workflow, the single agent and the agent team.

- Switching arms starts a fresh sandbox store at day 1.
- The agent arms call the model through Portkey, so they are greyed out if `PORTKEY_API_KEY` is
  missing.
- For the agent arms, the review panel also shows:
  - an **Agent activity** list: who acted (agent, supervisor, inventory or pricing specialist),
    which tool, and any rejected call with its error;
  - the usage: model calls, tool calls, input and output tokens, specialist consultations.
- If the gateway fails, the merchant gets a clear message and the review stays queued.

### What happened in the live check

Real runs on the dashboard store (every product near stockout, 8 alerts):

| Arm | Result | Model calls | Output tokens |
|---|---|---|---|
| Fixed | Proposal: 9 price changes + 7 orders ($307.80); approved, executed, advanced to day 2 | 0 | — |
| Single agent | Proposal: the same 16 actions | 3 | 1.2k |
| Team, specialist limit 1,000 | **Escalated** | 4 | 3.0k |
| Team, specialist limit 1,600 (run 1) | Proposal: 8 purchase orders | 4 | 3.5k |
| Team, specialist limit 1,600 (run 2) | Proposal: 8 purchase orders | 4 | 3.2k |

**Why the team escalated:** the supervisor asked the inventory specialist about 6 SKUs at once.
Both of the specialist's calls hit the 1,000-token per-call limit while the model was still
reasoning (`finish_reason: length`), so it returned nothing. By then too little of the 5,000
output budget was left to consult the pricing specialist. The supervisor correctly escalated:

```
"Specialist budget constraints prevented forecasting inputs. Several high-risk stockouts with
 short lead times; cannot validate or reconcile plans. Escalation for human merchant decision
 required."
```

**Your decision:** raise the specialist per-call limit to **1,600**. The 5,000 team cap still
bounds every call, and no other cap changed. **This must be disclosed in the report** along with
the 5,000 team cap.

**Still worth knowing:** in both successful team runs the pricing specialist got **no** model
calls, because the inventory specialist used most of the shared output budget. So the team's
proposals were orders only, with no price changes.

### Also fixed today

The README said no live model calls had been made and listed the agents as not built. Both are
corrected.

---

## 10. How a review day flows now (all parts together)

```mermaid
flowchart LR
    SIM[Simulator<br/>advances a day] --> MON[Monitor<br/>raises alerts]
    MON --> SCH[Scheduler<br/>queues review on day 1/4/7/10]
    SCH --> WRK[Investigation worker]
    WRK --> CTRL{Store's decision maker}
    CTRL --> FIX[Fixed workflow]
    CTRL --> AGT[Single agent<br/>via Portkey]
    CTRL --> TEAM[Agent team<br/>supervisor + 2 specialists]
    FIX --> PROP[Validated proposal]
    AGT --> PROP
    TEAM --> PROP
    PROP --> UI[Merchant dashboard]
    UI --> APP[Merchant approves<br/>exact hash]
    APP --> EXE[Executor<br/>applies once]
    EXE --> SIM
```

Each box logs in with its own restricted account. Only the merchant can approve, and only the
executor can change the store.

---

## 11. Testing

- **190 automated tests**, all passing. They use a real PostgreSQL database; the agent tests use a
  scripted fake model, so they are free and repeatable.
- Highlights:
  - one alert per problem;
  - review scheduled exactly once;
  - crash / lease-takeover / retry limit;
  - no duplicate proposals after a crash;
  - the full system matches the offline simulator;
  - agent: grounded proposal, rejected-then-corrected submission, budget exhaustion → escalation,
    tool caps, crash mid-call → resume with conservative billing, gateway errors visible.
  - team: the supervisor delegates and reconciles; specialists stay within their role; one shared
    budget, escalating when it runs out; a crash inside a specialist resumes that specialist.
  - dashboard: approval needs the exact hash; the receipt is shown; the agent arms need the
    gateway key; a scripted single agent's steps and usage appear in the review panel.

---

## 12. Git

Everything up to Step 5, plus our teammates' work, is merged into `main` on
`harenshylak/Ecommerce-Decision-Agent`:

```
981cd53  Step 1  monitor and alerts                    (phase-3a-monitoring,   PR #1)
c45ed7d  Step 2  scheduled reviews and workers         (phase-3b-scheduling,   PR #1)
874d0af  Step 3  full persisted episode                (phase-3b-scheduling,   PR #1)
7c36a2b  Step 4  single adaptive agent                 (phase-3d-single-agent, PR #2)
a80f678  Step 5  agent team                            (phase-3e-multi-agent,  PR #3)
0b71d65  Teammates: episode evidence + comparison      (evaluation-evidence,   PR #4)
616c75e  Teammates: local merchant dashboard           (merchant-demo-ui,      PR #5)
a951866  Today: arm selector, specialist limit 1,600   (demo-arm-selector,     PR #6, open)
```

---

## 13. What is left

| Step | What | Plain idea |
|---|---|---|
| — | Merge PR #6 | A teammate reviews and merges the arm selector before the demo |
| 6 | Hosted merchant app | The local dashboard covers the demo; hosting it with real sign-in is still to do |
| 7 | Evaluation | Run the development comparison (the harness exists), then the frozen 30 scenarios × 3 replicates × 3 arms = 270 episodes, and fill in the grounding scores |
| 8 | Report | Due Dec 10 |

Findings already worth putting in the report:
- The spike band check cut false alarms from 14 % to about 4 %.
- Overstock alerts churn early in an episode. This is because the day-1 forecast uses the last
  4 weeks of sales, while the simulator's demand uses a long-run weekday average.
- The full system reproduces the offline results exactly.
- The pilot's cost and token profile is in Section 6 (single agent) and Section 7 (team).
- **Disclose:** the team's output cap is 5,000 (vs 3,000), and its specialist per-call limit is
  1,600 (raised from 1,000 after the dashboard check).
- On a store where every product is low, the team spends most of its budget on the inventory
  specialist, and the pricing specialist goes unused.

---

## Glossary

- **Snapshot**: the store's current public state: stock, prices, cash and open orders.
- **Proposal**: a set of actions waiting for merchant approval. It can't be changed once stored.
- **Lease**: a time-limited claim on a job, so two workers never do the same review.
- **Escalation**: "a human should look at this". It counts as no change in experiments.
- **Fill rate**: units sold ÷ units customers wanted.
- **Core / extended**: results for the first 14 days / for all 28 days.
- **Portkey**: the course's gateway to the OpenAI model; the key lives only in `.env`.
- **Arm**: one of the three decision makers being compared: fixed workflow, single agent, agent team.
- **Supervisor / specialist**: in the agent team, the supervisor makes the final decision; the
  specialists (inventory, pricing) only recommend.
