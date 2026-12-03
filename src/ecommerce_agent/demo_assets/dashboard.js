"use strict";
/* Merchant dashboard: React 18 + htm (JSX-like tagged templates, no build step). */

const { useState, useEffect, useCallback, useRef } = React;
const html = htm.bind(React.createElement);

// ---- Formatting and labels --------------------------------------------------------------
const usdFmt = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const usd = (dollars) => usdFmt.format(dollars);
const money = (cents) => usdFmt.format(cents / 100);
const integer = new Intl.NumberFormat("en-US");
const decimal = new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 });
const percent = new Intl.NumberFormat("en-US", { style: "percent", maximumFractionDigits: 1 });
const signedUsd = (value) => (value >= 0 ? "+" : "−") + usd(Math.abs(value));
const modelCost = (value) => value == null ? "n/a" : value < 1 ? `${(value * 100).toFixed(2)}¢` : usd(value);
const plural = (n, word, many = word + "s") => `${integer.format(n)} ${n === 1 ? word : many}`;

const ARMS = {
  fixed: { label: "Fixed workflow", working: "Running the fixed workflow…" },
  single_agent: { label: "Single agent", working: "The AI agent is reviewing the store. This can take up to a minute…" },
  multi_agent: { label: "Agent team", working: "The agent team is reviewing the store. This can take up to a minute…" },
};
const ARM_ORDER = ["fixed", "single_agent", "multi_agent"];
const ALERTS = {
  stockout_risk: "Running out",
  supplier_delay: "Supplier delay",
  demand_spike: "Demand spike",
  overstock: "Too much stock",
};
const SEVERITY = { high: 0, medium: 1, low: 2 };
const TOOLS = {
  get_store_snapshot: "Read the store", forecast_demand: "Forecast demand",
  compare_plans: "Compare plans", validate_plan: "Check the plan against store rules",
  get_sales_history: "Read sales history", get_supplier_status: "Check suppliers",
  ask_inventory_specialist: "Ask the inventory specialist", ask_pricing_specialist: "Ask the pricing specialist",
  submit_recommendation: "Send a recommendation", submit_decision: "Submit the decision",
  briefing: "Receive forecasts for its products", model_error: "AI call failed",
};
const VIEWS = ["overview", "inventory", "safety", "compare"];
// M5 hides real item names (items are codes like HOUSEHOLD_1_234), so the simulator labels them
// "Synthetic label N". The dashboard shows illustrative names that fit each item's category and
// price; the M5 code stays visible in Inventory. Agents and evaluations still see the original data.
const DISPLAY_NAMES = {
  HOBBIES_2_113: "Craft glue sticks, 10 pack",
  HOUSEHOLD_1_234: "Scrub sponge",
  HOUSEHOLD_1_271: "Dish soap, 24 oz",
  HOUSEHOLD_1_344: "Laundry detergent, 50 oz",
  HOUSEHOLD_1_397: "Paper towels, 2 rolls",
  HOUSEHOLD_2_048: "Zip storage bags, 40 count",
  HOUSEHOLD_2_151: "Kitchen towels, 2 pack",
  HOUSEHOLD_2_156: "Storage bin, 16 qt",
  HOUSEHOLD_2_321: "Trash bags, 30 count",
  HOUSEHOLD_2_441: "LED light bulbs, 4 pack",
};
// Agents write SKU codes in their explanations, often shortened ("1_344"). Show the product name
// instead (the part before the comma, so lists of names stay readable).
const SHORT_NAMES = Object.fromEntries(Object.entries(DISPLAY_NAMES).map(([sku, n]) => [sku, n.split(",")[0]]));
const SUFFIXES = Object.keys(SHORT_NAMES).reduce((map, sku) => {
  const tail = sku.split("_").slice(-2).join("_");
  map[tail] = map[tail] === undefined ? sku : null; // null: shared suffix, leave as written.
  return map;
}, {});
function readable(text) {
  if (!text) return text;
  return text
    .replace(/\b(?:HOBBIES|HOUSEHOLD|FOODS)_\d_\d{3}\b/g, (sku) => SHORT_NAMES[sku] ?? sku)
    .replace(/(?<![\w.])(\d_\d{3})(?![\w])/g, (tail) => (SUFFIXES[tail] ? SHORT_NAMES[SUFFIXES[tail]] : tail));
}

function withDisplayNames(state) {
  for (const product of state?.snapshot?.products ?? []) {
    product.name = DISPLAY_NAMES[product.sku] ?? product.name;
  }
  return state;
}


// ---- Server access ----------------------------------------------------------------------
async function request(path, method = "GET", payload) {
  const headers = { "X-Demo-Action": "merchant-sandbox" };
  if (payload !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch("/demo/" + path, {
    method, headers, cache: "no-store",
    body: payload === undefined ? undefined : JSON.stringify(payload),
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(typeof body.detail === "string" ? body.detail : "The store could not complete that request.");
  }
  return withDisplayNames(await response.json());
}

function useHashView() {
  const read = () => {
    const hash = location.hash.slice(1);
    if (hash === "guardrails") return "safety";
    return VIEWS.includes(hash) ? hash : "overview";
  };
  const [view, setView] = useState(read);
  useEffect(() => {
    const onHash = () => { setView(read()); window.scrollTo(0, 0); };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  return view;
}

// ---- App --------------------------------------------------------------------------------
function App() {
  const view = useHashView();
  const [store, setStore] = useState(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const noticeTimer = useRef();

  const say = useCallback((text, kind = "info") => {
    clearTimeout(noticeTimer.current);
    setNotice(text ? { text, kind } : null);
    if (text && kind === "success") noticeTimer.current = setTimeout(() => setNotice(null), 5000);
  }, []);

  useEffect(() => {
    request("state").then(setStore).catch((error) => say(error.message, "error"));
  }, [say]);

  const act = useCallback(async (path, payload, working, done) => {
    if (busy) return;
    setBusy(true);
    say(working);
    try {
      setStore(await request(path, "POST", payload));
      say(done, "success");
    } catch (error) {
      say(error.message, "error");
      // A step can fail after the store recorded it, so show the store as it is now.
      try { setStore(await request("state")); } catch { /* Keep the visible error. */ }
    } finally {
      setBusy(false);
    }
  }, [busy, say]);

  useEffect(() => {
    const titles = { overview: "Store overview", inventory: "Inventory", safety: "Safety checks", compare: "Compare strategies" };
    document.title = `${titles[view]} | Warehouse 01`;
  }, [view]);

  return html`
    <a className="skip" href="#main">Skip to content</a>
    <${Sidebar} view=${view} store=${store} busy=${busy} act=${act} />
    <main id="main" tabIndex="-1">
      ${notice && html`<div className=${"notice toast " + notice.kind} role="status" aria-live="polite">${notice.text}</div>`}
      ${view === "overview" && html`<${Overview} store=${store} busy=${busy} act=${act} />`}
      ${view === "inventory" && html`<${Inventory} store=${store} />`}
      ${view === "safety" && html`<${Safety} arms=${store?.arms} />`}
      ${view === "compare" && html`<${Compare} />`}
    </main>`;
}

// ---- Sidebar ----------------------------------------------------------------------------
function Sidebar({ view, store, busy, act }) {
  const [pending, setPending] = useState(null); // A requested strategy switch or restart.
  const links = [
    ["overview", "Store overview"], ["inventory", "Inventory"],
    ["safety", "Safety checks"], ["compare", "Compare strategies"],
  ];
  const restart = (arm) => {
    setPending(null);
    act("reset", arm ? { arm } : undefined, "Setting up a fresh store at day 1…",
      arm ? `Recommendations now come from the ${ARMS[arm].label.toLowerCase()}.` : "Store restarted at day 1.");
  };
  return html`
    <aside className="side">
      <div className="store-id">
        <span className="store-mark" aria-hidden="true">W1</span>
        <span><strong>Warehouse 01</strong><small>Household and hobbies</small></span>
      </div>
      <nav aria-label="Dashboard">
        ${links.map(([key, label]) => html`
          <a key=${key} href=${"#" + key} aria-current=${view === key ? "page" : undefined}>${label}</a>`)}
      </nav>
      <div className="sandbox">
        <label htmlFor="arm">Recommendations by</label>
        <select id="arm" disabled=${!store || busy} value=${pending?.arm ?? store?.arm ?? "fixed"}
          onChange=${(e) => setPending(e.target.value === store.arm ? null : { arm: e.target.value })}>
          ${ARM_ORDER.map((arm) => html`
            <option key=${arm} value=${arm} disabled=${!store?.arms?.[arm]}>${ARMS[arm].label}</option>`)}
        </select>
        ${pending
          ? html`<div className="confirm">
              <p>${pending.arm ? `Switch to the ${ARMS[pending.arm].label.toLowerCase()}? ` : ""}This restarts the store at day 1.</p>
              <div>
                <button className="button small primary" type="button" onClick=${() => restart(pending.arm)}>Restart</button>
                <button className="button small" type="button" onClick=${() => setPending(null)}>Cancel</button>
              </div>
            </div>`
          : html`<button className="link-button" type="button" disabled=${!store || busy}
              onClick=${() => setPending({})}>Restart at day 1</button>`}
      </div>
    </aside>`;
}

// ---- Store overview ---------------------------------------------------------------------
function Overview({ store, busy, act }) {
  if (!store) return html`<p className="quiet">Loading the store…</p>`;
  const { snapshot, review, proposal } = store;
  const day = Math.min(snapshot.day, store.total_days);
  const status = proposal?.status;
  const reviewing = ["QUEUED", "LEASED"].includes(review?.state);
  const deciding = ["PENDING", "APPROVED"].includes(status);
  const blocked = busy || store.complete || !store.execution_enabled || reviewing || deciding;
  const hint = store.complete ? "All 28 days are done."
    : review?.state === "QUEUED" ? "Run today's review first."
    : status === "PENDING" ? "Approve or reject the recommendation first."
    : status === "APPROVED" ? "Apply the approved changes first." : "";
  const inbound = snapshot.open_purchase_orders.filter((o) => o.status === "pending");

  return html`
    <section aria-labelledby="overview-title">
      <header className="page-head">
        <div>
          <h1 id="overview-title">Store overview</h1>
          <p className="day-line"><strong>Day ${day}</strong> of ${store.total_days}</p>
        </div>
        <div className="day-control">
          <div className="track" role="progressbar" aria-label="Days elapsed"
            aria-valuemin="0" aria-valuemax=${store.total_days} aria-valuenow=${day}>
            <span style=${{ width: `${(100 * day) / store.total_days}%` }}></span>
          </div>
          <button className="button" type="button" disabled=${blocked}
            onClick=${() => act("advance", { snapshot_version: snapshot.snapshot_version }, "Moving to the next day…", "Moved to the next day.")}>
            ${store.complete ? "All days done" : "Next day"}
          </button>
          ${hint && html`<small>${hint}</small>`}
        </div>
      </header>

      <dl className="kpis" aria-label="Store totals">
        <div><dt>Cash</dt><dd>${money(snapshot.cash_cents)}</dd></div>
        <div><dt>Units in stock</dt><dd>${integer.format(snapshot.inventory.reduce((t, i) => t + i.stock, 0))}</dd></div>
        <div><dt>Open alerts</dt><dd>${store.alerts.length}</dd></div>
        <div><dt>Orders on the way</dt><dd>${inbound.length}</dd></div>
      </dl>

      <div className="overview-grid">
        <${Recommendation} store=${store} busy=${busy} act=${act} />
        <${Alerts} store=${store} />
      </div>
    </section>`;
}

function stepState(review, status) {
  // Which of Review → Your decision → Apply → Done is complete, current, or not reached.
  if (!review) return {};
  if (["QUEUED", "LEASED"].includes(review.state)) return { review: "current" };
  if (!status) return { review: "done", decide: "skipped", apply: "skipped", done: "done" };
  if (status === "PENDING") return { review: "done", decide: "current" };
  if (status === "APPROVED") return { review: "done", decide: "done", apply: "current" };
  if (status === "EXECUTED") return { review: "done", decide: "done", apply: "done", done: "done" };
  return { review: "done", decide: "done", apply: "skipped", done: "done" };
}

const STATUS = {
  QUEUED: ["Review ready", "warn"], LEASED: ["Reviewing", "warn"],
  PENDING: ["Needs your approval", "warn"], APPROVED: ["Approved", "info"],
  EXECUTED: ["Applied", "ok"], REJECTED: ["Rejected", "muted"],
  NO_OP: ["No changes proposed", "muted"], ESCALATED: ["Needs your attention", "bad"],
  TIMED_OUT: ["Timed out", "bad"], FAILED: ["Review failed", "bad"],
  STALE: ["Out of date", "muted"], EXPIRED: ["Expired", "muted"], FAILED_SAFE: ["Stopped safely", "bad"],
};

function Recommendation({ store, busy, act }) {
  const { review, proposal, snapshot } = store;
  const status = proposal?.status ?? review?.state;
  const [label, tone] = STATUS[review?.state === "QUEUED" && busy ? "LEASED" : status] ?? ["No review today", "muted"];
  const steps = stepState(review, proposal?.status);
  const nextReview = store.review_days.find((d) => d > snapshot.day);

  let body;
  if (!review) {
    body = html`<p className="lead">No review today.${nextReview ? ` The next one is on day ${nextReview}.` : ""}</p>`;
  } else if (review.state === "LEASED" || (review.state === "QUEUED" && busy)) {
    body = html`<p className="lead">${ARMS[store.arm].working}</p>`;
  } else if (review.state === "QUEUED") {
    body = html`
      <p className="lead">The day ${review.review_day} review is ready to run for ${plural(store.alerts.length, "open alert")}.</p>
      <p className="quiet">Recommendations come from the ${ARMS[store.arm].label.toLowerCase()}. Nothing changes until you approve.</p>`;
  } else {
    body = html`
      ${review.outcome?.explanation && html`<p className="lead">${readable(review.outcome.explanation)}</p>`}
      ${!review.outcome?.explanation && html`<p className="lead">The review ended without a recommendation.</p>`}
      ${proposal?.status === "EXECUTED" && proposal.execution
        ? html`<${Receipt} receipt=${proposal.execution} store=${store} />`
        : proposal && html`<${Changes} proposal=${proposal} snapshot=${snapshot} />`}
      ${proposal?.status === "REJECTED" && html`<p className="callout">You rejected this bundle. Nothing in the store changed.</p>`}`;
  }

  const buttons = [];
  if (review?.state === "QUEUED") {
    buttons.push(html`<button key="run" className="button primary" type="button" disabled=${busy}
      onClick=${() => act("review", undefined, ARMS[store.arm].working, "Review finished.")}>Run today's review</button>`);
  }
  if (proposal?.status === "PENDING") {
    const decide = (choice, working, done) => () => act(`proposals/${proposal.proposal_id}/${choice}`,
      { payload_hash: proposal.payload_hash }, working, done);
    buttons.push(
      html`<button key="approve" className="button primary" type="button" disabled=${busy}
        onClick=${decide("approve", "Recording your approval…", "Approved. Apply the changes to update the store.")}>Approve</button>`,
      html`<button key="reject" className="button" type="button" disabled=${busy}
        onClick=${decide("reject", "Recording your decision…", "Rejected. Nothing in the store changed.")}>Reject</button>`);
  }
  if (proposal?.status === "PENDING") {
    buttons.push(html`<small key="hint">Nothing changes until you approve.</small>`);
  }
  if (proposal?.status === "APPROVED") {
    buttons.push(html`<button key="apply" className="button primary" type="button" disabled=${busy}
      onClick=${() => act("execute", undefined, "Applying the approved changes…", "Changes applied to the store.")}>Apply changes</button>`);
  }

  return html`
    <section className="rec" aria-labelledby="rec-title">
      <header className="rec-head">
        <h2 id="rec-title">${!review ? "Recommendation" : store.complete || review.review_day < snapshot.day ? `Last recommendation (day ${review.review_day})` : `Day ${review.review_day} recommendation`}</h2>
        <span className=${"pill " + tone}>${label}</span>
      </header>
      <ol className="steps" aria-label="Decision steps">
        ${[["review", "Review"], ["decide", "Your decision"], ["apply", "Apply"], ["done", "Done"]].map(([key, text]) => html`
          <li key=${key} className=${steps[key] ?? ""} aria-current=${steps[key] === "current" ? "step" : undefined}>${text}</li>`)}
      </ol>
      <div className="rec-body">${body}</div>
      ${buttons.length > 0 && html`<div className="rec-actions">${buttons}</div>`}
      ${review && !["QUEUED", "LEASED"].includes(review.state) && html`<${HowDecided} review=${review} arm=${store.arm} store=${store} />`}
    </section>`;
}

function Changes({ proposal, snapshot }) {
  const products = new Map(snapshot.products.map((p) => [p.sku, p]));
  const leads = new Map(snapshot.suppliers.map((s) => [s.supplier_id, s.lead_time_days]));
  const actions = proposal.payload.actions;
  const prices = actions.filter((a) => a.action_type === "set_price");
  const orders = actions.filter((a) => a.action_type === "create_purchase_order");
  const spend = orders.reduce((t, a) => t + a.quantity * (products.get(a.sku)?.cost_cents ?? 0), 0);
  const name = (sku) => products.get(sku)?.name ?? sku;

  return html`
    <div className="changes">
      ${prices.length > 0 && html`
        <h3>${plural(prices.length, "price change")}</h3>
        <table className="change-table">
          <thead><tr><th scope="col">Product</th><th scope="col" className="num">Now</th><th scope="col" className="num">New</th></tr></thead>
          <tbody>${prices.map((a) => {
            const now = products.get(a.sku)?.price_cents;
            const diff = now ? (a.price_cents - now) / now : 0;
            return html`<tr key=${a.sku}>
              <td>${name(a.sku)}</td>
              <td className="num">${now ? money(now) : "–"}</td>
              <td className="num"><strong>${money(a.price_cents)}</strong>
                ${diff !== 0 && html` <small className=${diff > 0 ? "up" : "down"}>${diff > 0 ? "+" : "−"}${percent.format(Math.abs(diff))}</small>`}</td>
            </tr>`;
          })}</tbody>
        </table>`}
      ${orders.length > 0 && html`
        <h3>${plural(orders.length, "purchase order")}</h3>
        <table className="change-table">
          <thead><tr><th scope="col">Product</th><th scope="col" className="num">Units</th><th scope="col" className="num">Cost</th><th scope="col" className="num">Arrives</th></tr></thead>
          <tbody>${orders.map((a) => {
            const product = products.get(a.sku);
            return html`<tr key=${a.sku}>
              <td>${name(a.sku)}</td>
              <td className="num">${integer.format(a.quantity)}</td>
              <td className="num">${product ? money(a.quantity * product.cost_cents) : "–"}</td>
              <td className="num">${product ? `day ${snapshot.day + leads.get(product.supplier_id)}` : "–"}</td>
            </tr>`;
          })}</tbody>
          <tfoot><tr><th scope="row">Product cost</th><td></td><td className="num"><strong>${money(spend)}</strong></td><td></td></tr></tfoot>
        </table>`}
      ${["PENDING", "APPROVED"].includes(proposal.status) && html`
        <p className="lock">
          <span className="lock-icon" aria-hidden="true"></span>
          <span>Your approval covers exactly this list, fingerprint <code>${proposal.payload_hash.slice(0, 8)}</code>.
          If anything changes, it needs a new approval. <a href="#safety">See the safety checks</a></span>
        </p>`}
    </div>`;
}

function Receipt({ receipt, store }) {
  const before = new Map(receipt.before.products.map((p) => [p.sku, p]));
  const changed = receipt.after.products.filter((p) => before.get(p.sku)?.price_cents !== p.price_cents);
  const orders = receipt.effects?.new_orders ?? [];
  const units = orders.reduce((t, o) => t + o.quantity, 0);
  const names = new Map(store.snapshot.products.map((p) => [p.sku, p.name]));
  return html`
    <figure className="receipt" aria-label="Execution receipt">
      <div className="receipt-paper">
        <p className="receipt-title">Warehouse 01<br />Changes applied</p>
        <p className="receipt-row"><span>Day</span><span>${receipt.after.day}</span></p>
        <hr />
        ${changed.map((p) => html`
          <p className="receipt-row" key=${p.sku}><span>${names.get(p.sku) ?? p.sku}</span>
            <span>${money(before.get(p.sku).price_cents)} → ${money(p.price_cents)}</span></p>`)}
        ${changed.length > 0 && html`<hr />`}
        <p className="receipt-row"><span>Purchase orders</span><span>${orders.length}</span></p>
        <p className="receipt-row"><span>Units ordered</span><span>${integer.format(units)}</span></p>
        <hr />
        <p className="receipt-row"><span>Cash before</span><span>${money(receipt.before.cash_cents)}</span></p>
        <p className="receipt-row total"><span>Cash after</span><span>${money(receipt.after.cash_cents)}</span></p>
        <hr />
        <p className="receipt-id">Receipt ${receipt.execution_id.slice(0, 8)}</p>
        <span className="stamp" aria-hidden="true">Applied once</span>
      </div>
    </figure>`;
}

function answerText(answer) {
  if (answer.actions === null) return "— no recommendation: the team's review budget ran out before it could answer.";
  if (answer.actions === 0) return "— recommended no changes.";
  return `— recommended ${plural(answer.actions, "change")}.`;
}

function HowDecided({ review, arm, store }) {
  const usage = review.usage ?? {};
  const facts = [];
  if (usage.model_calls) facts.push(plural(usage.model_calls, "AI call"));
  if (usage.tool_calls) facts.push(plural(usage.tool_calls, "tool call"));
  if (usage.input_tokens) facts.push(`${integer.format(usage.input_tokens + (usage.output_tokens ?? 0))} tokens`);
  if (usage.delegations) facts.push(plural(usage.delegations, "specialist question"));
  const role = (conv) => conv.split(":")[0];
  const who = (conv) => conv === "main" ? (arm === "multi_agent" ? "Supervisor" : "Agent")
    : { inventory: "Inventory specialist", pricing: "Pricing specialist" }[role(conv)] ?? conv;
  // Specialist steps are saved before the supervisor's question finishes, so group them under
  // the question that started them (their conversation id ends with that call's id).
  const steps = review.steps ?? [];
  const main = steps.filter((s) => s.conv === "main");
  const childrenOf = (step) => steps.filter((s) => s.conv !== "main" && step.call_id && s.conv.endsWith(`:${step.call_id}`));
  const shown = new Set(main.flatMap((s) => childrenOf(s)));
  const orphans = steps.filter((s) => s.conv !== "main" && !shown.has(s));
  const trail = facts.length > 0 || review.last_error || steps.length > 0;
  const line = (step, i) => html`
    <li key=${i} className=${step.name === "model_error" ? "bad-text" : ""}>
      ${arm === "multi_agent" && html`<strong>${who(step.conv)}</strong> `}${TOOLS[step.name] ?? step.name}
      ${step.error && html`<small className="bad-text"> Refused: ${step.error}</small>`}
      ${step.answer && html`<small className="quiet"> ${answerText(step.answer)}</small>`}
      ${childrenOf(step).length > 0 && html`<ol className="trail sub">${childrenOf(step).map(line)}</ol>`}
    </li>`;
  return html`
    ${trail && html`<details className="how">
      <summary>How this was decided</summary>
      ${facts.length > 0 && html`<p className="quiet">${facts.join(", ")}</p>`}
      ${review.last_error && html`<p className="quiet">Status: ${review.last_error}</p>`}
      ${steps.length > 0 && html`
        <ol className="trail">${[...orphans, ...main].map(line)}</ol>`}
    </details>`}
    ${review.tools.length > 0 && html`<${Evidence} records=${review.tools} store=${store} />`}`;
}

// ---- Recorded evidence, in plain language ---------------------------------------------
// Every tool result the decision used is stored with its inputs and data date. These views read
// those records directly; nothing here is recomputed or estimated by the dashboard.
const dollarsFromMilli = (millicents) => millicents / 100000; // 1 cent = 1,000 millicents.
const EVIDENCE_TITLES = {
  get_store_snapshot: "Store snapshot", forecast_demand: "Demand forecast",
  get_sales_history: "Sales history", get_supplier_status: "Supplier status",
  compare_plans: "Plan comparison", validate_plan: "Store rules check",
};
const VIOLATIONS = {
  invalid_schema: "The plan was not in a valid format",
  stale_snapshot: "The store changed after the plan was made",
  stale_policy: "The store rules changed after the plan was made",
  outside_review: "Changes are only allowed on review days",
  unknown_sku: "The plan names a product the store does not sell",
  duplicate_action: "The plan changes the same product twice",
  order_cap: "An order is above or below the allowed size",
  case_pack: "An order is not in whole cases",
  price_range: "A price is outside the allowed range",
  margin: "A price would sell below the minimum margin",
  cooldown: "A price was changed too recently",
  cash: "Not enough cash after keeping the holding reserve",
};

function Evidence({ records, store }) {
  // Names and current prices as of this review, from its own snapshot record when present.
  const snapshot = records.find((r) => r.tool === "get_store_snapshot")?.result ?? store.snapshot;
  const products = new Map(snapshot.products.map((p) => [p.sku, p]));
  const name = (sku) => DISPLAY_NAMES[sku] ?? products.get(sku)?.name ?? sku;
  const ctx = { products, name, store };
  return html`
    <details className="how evidence">
      <summary>Evidence used (${plural(records.length, "record")})</summary>
      <p className="quiet">Each record is a saved tool result: what was asked, the data date, and what came back.</p>
      <ol className="ev-list">
        ${records.map((record, i) => html`<${EvidenceItem} key=${record.tool_call_id} index=${i + 1} record=${record} ctx=${ctx} />`)}
      </ol>
    </details>`;
}

function EvidenceItem({ index, record, ctx }) {
  const view = EVIDENCE_VIEWS[record.tool];
  const { summary, body } = view ? view(record.result, ctx, record) : { summary: "Recorded result", body: null };
  return html`
    <li className="ev">
      <details>
        <summary>
          <span className="ev-step">${index}</span>
          <span className="ev-title">${EVIDENCE_TITLES[record.tool] ?? TOOLS[record.tool] ?? record.tool}</span>
          <span className="ev-summary">${summary}</span>
        </summary>
        <div className="ev-body">
          ${body}
          <p className="ev-meta">Data as of ${record.as_of ?? "–"}, record ${String(record.tool_call_id).replace(/^tool:/, "").slice(0, 8)}</p>
          ${record.warnings?.length > 0 && html`<ul className="ev-notes">${record.warnings.map((w) => html`<li key=${w}>${w}</li>`)}</ul>`}
        </div>
      </details>
    </li>`;
}

function Spark({ values, flags = [], tone = "action" }) {
  // A tiny bar chart: one bar per day. Flagged days (sold out) are drawn in red.
  const max = Math.max(...values, 1);
  const w = 4, gap = 1.5, h = 24;
  return html`
    <svg className=${"spark " + tone} width=${values.length * (w + gap)} height=${h} role="img"
      aria-label=${`Daily values: ${values.map((v) => decimal.format(v)).join(", ")}`}>
      ${values.map((v, i) => html`<rect key=${i} x=${i * (w + gap)} y=${h - Math.max(1, (v / max) * h)}
        width=${w} height=${Math.max(1, (v / max) * h)} className=${flags[i] ? "flag" : ""} />`)}
    </svg>`;
}

const EVIDENCE_VIEWS = {
  get_store_snapshot(result, { name }) {
    const stock = new Map(result.inventory.map((i) => [i.sku, i.stock]));
    const units = result.inventory.reduce((t, i) => t + i.stock, 0);
    const open = result.open_purchase_orders.filter((o) => o.status === "pending");
    const rows = [...result.products].sort((a, b) => stock.get(a.sku) - stock.get(b.sku));
    return {
      summary: `Day ${result.day}: ${money(result.cash_cents)} cash, ${plural(units, "unit")} in stock, ${plural(open.length, "open order")}`,
      body: html`
        <table className="ev-table">
          <thead><tr><th scope="col">Product</th><th scope="col" className="num">In stock</th><th scope="col" className="num">Price</th><th scope="col" className="num">Unit cost</th></tr></thead>
          <tbody>${rows.map((p) => html`<tr key=${p.sku} className=${stock.get(p.sku) <= 2 ? "low" : ""}>
            <td>${name(p.sku)}</td><td className="num">${integer.format(stock.get(p.sku))}</td>
            <td className="num">${money(p.price_cents)}</td><td className="num">${money(p.cost_cents)}</td></tr>`)}</tbody>
        </table>`,
    };
  },

  forecast_demand(result, { name }, record) {
    const series = Array.isArray(result) ? result : [result];
    const week = (s) => s.points.slice(0, 7);
    const sum = (points, key) => points.reduce((t, p) => t + p[key], 0);
    const total = series.reduce((t, s) => t + sum(week(s), "mean_units"), 0);
    const horizon = record.inputs?.horizon ?? series[0]?.points.length;
    return {
      summary: `${plural(series.length, "product")}, about ${integer.format(Math.round(total))} units expected in the next 7 days`,
      body: html`<div>
        <p className="ev-lead">Model <strong>${series[0]?.model_id ?? "–"}</strong>, ${horizon}-day horizon. The range covers 80% of past forecast errors.</p>
        <table className="ev-table">
          <thead><tr><th scope="col">Product</th><th scope="col" className="num">Next 7 days</th><th scope="col" className="num">80% range</th><th scope="col">Day by day (${horizon} days)</th></tr></thead>
          <tbody>${series.map((s) => html`<tr key=${s.sku}>
            <td>${name(s.sku)}</td>
            <td className="num"><strong>${decimal.format(sum(week(s), "mean_units"))}</strong></td>
            <td className="num">${decimal.format(sum(week(s), "lower_80_units"))} to ${decimal.format(sum(week(s), "upper_80_units"))}</td>
            <td><${Spark} values=${s.points.map((p) => p.mean_units)} /></td></tr>`)}</tbody>
        </table></div>`,
    };
  },

  get_sales_history(result, { name }) {
    const bySku = new Map();
    for (const row of result) (bySku.get(row.sku) ?? bySku.set(row.sku, []).get(row.sku)).push(row);
    const days = Math.max(0, ...[...bySku.values()].map((rows) => rows.length));
    return {
      summary: `${plural(bySku.size, "product")}, last ${plural(days, "day")} of sales`,
      body: html`
        <table className="ev-table">
          <thead><tr><th scope="col">Product</th><th scope="col" className="num">Units sold</th><th scope="col" className="num">Per day</th><th scope="col" className="num">Sold out</th><th scope="col">Day by day</th></tr></thead>
          <tbody>${[...bySku].map(([sku, rows]) => {
            const units = rows.reduce((t, r) => t + r.sales_units, 0);
            const out = rows.filter((r) => r.ended_without_stock).length;
            return html`<tr key=${sku}>
              <td>${name(sku)}<small>${rows[0].date} to ${rows.at(-1).date}</small></td>
              <td className="num"><strong>${integer.format(units)}</strong></td>
              <td className="num">${decimal.format(units / rows.length)}</td>
              <td className=${"num" + (out ? " bad-text" : "")}>${out ? plural(out, "day") : "–"}</td>
              <td><${Spark} values=${rows.map((r) => r.sales_units)} flags=${rows.map((r) => r.ended_without_stock)} tone="ink" /></td></tr>`;
          })}</tbody>
        </table>`,
    };
  },

  get_supplier_status(result, { name }) {
    const orders = result.pending_orders ?? [];
    return {
      summary: `Deliveries take ${result.suppliers.map((s) => `${s.lead_time_days} days`).join(" or ")}; ${orders.length ? `${plural(orders.length, "order")} on the way` : "nothing on the way"}`,
      body: orders.length ? html`
        <table className="ev-table">
          <thead><tr><th scope="col">Product</th><th scope="col" className="num">Units</th><th scope="col" className="num">Due</th></tr></thead>
          <tbody>${orders.map((o, i) => html`<tr key=${i}><td>${name(o.sku)}</td><td className="num">${integer.format(o.quantity)}</td>
            <td className="num">day ${o.visible_eta_day ?? o.eta_day ?? "–"}</td></tr>`)}</tbody>
        </table>` : html`<p className="ev-lead">No orders are on the way.</p>`,
    };
  },

  compare_plans(result, { products, name }) {
    const gain = dollarsFromMilli(result.incremental_profit_millicents ?? 0);
    const chosen = result.selected, base = result.no_op;
    const actions = result.actions ?? [];
    const priceFor = new Map(actions.filter((a) => a.action_type === "set_price").map((a) => [a.sku, a.price_cents]));
    const orderFor = new Map(actions.filter((a) => a.action_type === "create_purchase_order").map((a) => [a.sku, a.quantity]));
    const bySku = new Map();
    for (const c of result.candidates ?? []) (bySku.get(c.sku) ?? bySku.set(c.sku, []).get(c.sku)).push(c);
    const range = (s) => `${usd(dollarsFromMilli(s.profit_p10_millicents))} to ${usd(dollarsFromMilli(s.profit_p90_millicents))}`;
    const sens = result.elasticity_sensitivity ?? [];
    return {
      summary: actions.length
        ? `Best plan: ${plural(actions.length, "change")}, ${signedUsd(gain)} expected profit vs doing nothing`
        : "Doing nothing was the best plan",
      body: html`<div>
        ${chosen && base && html`<div>
          <div className="ev-compare">
            <div><span>Do nothing</span><strong>${usd(dollarsFromMilli(base.expected_profit_millicents))}</strong>
              <small>likely ${range(base)}, ${percent.format(base.expected_fill_rate)} in stock</small></div>
            <div className="pick"><span>Chosen plan</span><strong>${usd(dollarsFromMilli(chosen.expected_profit_millicents))}</strong>
              <small>likely ${range(chosen)}, ${percent.format(chosen.expected_fill_rate)} in stock</small></div>
          </div>
          <p className="ev-lead">Expected profit over the next ${chosen.horizon_days} days, from ${chosen.rollouts} simulated futures each. "Likely" is the middle 80% of those futures.</p></div>`}
        ${bySku.size > 0 && html`
          <table className="ev-table">
            <thead><tr><th scope="col">Product</th><th scope="col" className="num">Options tried</th><th scope="col">Chosen</th><th scope="col" className="num">Gain vs no change</th></tr></thead>
            <tbody>${[...bySku].map(([sku, options]) => {
              const now = products.get(sku)?.price_cents;
              const price = priceFor.get(sku) ?? now;
              const units = orderFor.get(sku) ?? 0;
              const match = options.find((o) => o.price_cents === price && o.order_units === units);
              const parts = [];
              if (priceFor.has(sku)) parts.push(`price ${money(now)} → ${money(price)}`);
              if (units) parts.push(`order ${integer.format(units)}`);
              return html`<tr key=${sku}>
                <td>${name(sku)}</td><td className="num">${options.length}</td>
                <td>${parts.length ? parts.join(", ") : html`<span className="quiet">no change</span>`}</td>
                <td className="num">${match ? signedUsd(dollarsFromMilli(match.incremental_profit_millicents)) : "–"}</td></tr>`;
            })}</tbody>
          </table>`}
        ${sens.length > 0 && html`
          <p className="ev-lead">Price sensitivity check: the plan earns ${sens.map((s) => `${usd(dollarsFromMilli(s.expected_profit_millicents))} if customers react ${s.elasticity_assumption < -1 ? "more" : "less"} strongly to price`).join(", and ")}.</p>`}</div>`,
    };
  },

  validate_plan(result) {
    const violations = result.violations ?? [];
    return {
      summary: result.feasible ? `Passed. Order spend ${money(result.procurement_spend_cents)}`
        : `Failed: ${violations.length ? (VIOLATIONS[violations[0].code] ?? violations[0].message).toLowerCase() : "see details"}${violations.length > 1 ? ` and ${violations.length - 1} more` : ""}`,
      body: html`<div>
        <dl className="ev-facts">
          <div><dt>Result</dt><dd><span className=${"pill " + (result.feasible ? "ok" : "bad")}>${result.feasible ? "Passed" : "Failed"}</span></dd></div>
          <div><dt>Order spend</dt><dd>${money(result.procurement_spend_cents)}</dd></div>
          <div><dt>Cash kept for holding costs</dt><dd>${usd(dollarsFromMilli(result.holding_reserve_millicents))}</dd></div>
          <div><dt>Store rules version</dt><dd>${result.policy_version}</dd></div>
        </dl>
        ${violations.length > 0 && html`<ul className="ev-problems">${violations.map((v, i) => html`
          <li key=${i}>${VIOLATIONS[v.code] ?? v.message}${v.sku ? ` (${v.sku})` : ""}</li>`)}</ul>`}</div>`,
    };
  },
};

function alertFact(alert) {
  const e = alert.evidence ?? {};
  if (alert.alert_type === "stockout_risk" && e.covered_days != null) return `${plural(e.covered_days, "day")} of stock left`;
  if (alert.alert_type === "supplier_delay" && e.published_eta_day != null) return `Order now due day ${e.published_eta_day}`;
  if (alert.alert_type === "demand_spike" && e.actual_units != null) return `Sold ${e.actual_units}, expected ${decimal.format(e.expected_units)}`;
  if (alert.alert_type === "overstock" && e.covered_days != null) return `${plural(e.covered_days, "day")} of stock`;
  if (e.stock != null) return `${plural(e.stock, "unit")} in stock`;
  return "";
}

function Alerts({ store }) {
  const names = new Map(store.snapshot.products.map((p) => [p.sku, p.name]));
  const alerts = [...store.alerts].sort((a, b) => SEVERITY[a.severity] - SEVERITY[b.severity]);
  return html`
    <section className="alerts" aria-labelledby="alerts-title">
      <h2 id="alerts-title">Alerts</h2>
      ${alerts.length === 0
        ? html`<p className="quiet">Nothing needs attention.</p>`
        : html`<ul className="alert-list">${alerts.map((alert) => html`
            <li key=${alert.alert_id} className=${"sev-" + alert.severity}>
              <span className="sev-dot" aria-label=${alert.severity + " priority"}></span>
              <span>
                <strong>${ALERTS[alert.alert_type] ?? alert.alert_type}</strong>
                <span className="alert-product">${names.get(alert.sku) ?? alert.sku}</span>
                <small>${alertFact(alert)}</small>
              </span>
            </li>`)}
          </ul>`}
    </section>`;
}

// ---- Inventory --------------------------------------------------------------------------
function Inventory({ store }) {
  if (!store) return html`<p className="quiet">Loading the store…</p>`;
  const { products, inventory, suppliers, open_purchase_orders: orders } = store.snapshot;
  const stock = new Map(inventory.map((i) => [i.sku, i.stock]));
  const leads = new Map(suppliers.map((s) => [s.supplier_id, s.lead_time_days]));
  const pending = orders.filter((o) => o.status === "pending");
  return html`
    <section aria-labelledby="inventory-title">
      <header className="page-head"><div>
        <h1 id="inventory-title">Inventory</h1>
        <p className="quiet">${products.length} products, day ${store.snapshot.day}. Names are illustrative; M5 lists items only by the code shown under each name.</p>
      </div></header>
      <div className="sheet table-scroll"><table>
        <thead><tr>
          <th scope="col">Product</th><th scope="col" className="num">In stock</th>
          <th scope="col" className="num">Price</th><th scope="col" className="num">On the way</th>
          <th scope="col">Supplier</th>
        </tr></thead>
        <tbody>${products.map((p) => {
          const incoming = pending.filter((o) => o.sku === p.sku);
          const units = incoming.reduce((t, o) => t + o.quantity, 0);
          const level = stock.get(p.sku);
          return html`<tr key=${p.sku}>
            <td><strong>${p.name}</strong><small>${p.sku}</small></td>
            <td className=${"num" + (level === 0 ? " bad-text" : "")}>${integer.format(level)}</td>
            <td className="num">${money(p.price_cents)}${p.price_cents !== p.reference_price_cents
              && html`<small>list ${money(p.reference_price_cents)}</small>`}</td>
            <td className="num">${units ? integer.format(units) : "–"}${units > 0
              && html`<small>arrives day ${Math.min(...incoming.map((o) => o.visible_eta_day))}</small>`}</td>
            <td>${leads.get(p.supplier_id) <= 3 ? "Fast" : "Standard"}<small>${leads.get(p.supplier_id)} day delivery</small></td>
          </tr>`;
        })}</tbody>
      </table></div>
    </section>`;
}

// ---- Safety checks ----------------------------------------------------------------------
const RULES = [
  { group: "Unapproved price change", title: "No price change without approval",
    text: "The AI can only propose. Prices change only after you approve that exact list." },
  { group: "Duplicate order after a retry", title: "No duplicate orders on retry",
    text: "Double clicks and crashes after saving still place each order once." },
];
const COUNTERS = [
  ["approvals", "Approvals"], ["execution_jobs", "Apply jobs"],
  ["executions", "Receipts"], ["purchase_orders", "Purchase orders"],
];

function Safety({ arms }) {
  const [result, setResult] = useState(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState(null);
  const [arm, setArm] = useState("fixed");
  const run = async () => {
    setRunning(true); setError(null); setResult(null);
    try { setResult(await request("guardrails", "POST", { arm })); }
    catch (e) { setError(e.message); }
    finally { setRunning(false); }
  };
  const checks = result?.checks ?? [];
  const held = checks.filter((c) => c.passed).length;
  const final = checks.find((c) => c.group === "Result");
  const source = result?.source;

  return html`
    <section aria-labelledby="safety-title">
      <header className="page-head">
        <div>
          <h1 id="safety-title">Safety checks</h1>
          <p className="quiet">Each check tries to break a rule on a separate test store, then reads the store to see what changed. Your store is not touched.</p>
        </div>
        <div className="safety-run">
          <label htmlFor="guard-arm">Proposal written by</label>
          <select id="guard-arm" value=${arm} disabled=${running} onChange=${(e) => setArm(e.target.value)}>
            ${ARM_ORDER.map((a) => html`
              <option key=${a} value=${a} disabled=${a !== "fixed" && !arms?.[a]}>${ARMS[a].label}</option>`)}
          </select>
          <button className="button primary" type="button" onClick=${run} disabled=${running}>
            ${running ? "Running checks…" : result ? "Run again" : "Run safety checks"}</button>
        </div>
      </header>
      ${running && arm !== "fixed" && html`<p className="quiet" role="status">The ${ARMS[arm].label.toLowerCase()} is writing a real proposal first. This can take a minute or two.</p>`}
      ${error && html`<p className="notice error" role="alert">${error}</p>`}
      ${source && html`<p className="quiet source-line">Tested proposal: ${plural(source.changes, "change")} written by the ${ARMS[source.arm].label.toLowerCase()}${source.arm === "fixed" ? ", no AI calls" : `, using ${plural(source.model_calls, "AI call")}`}${source.attempts > 1 ? ` (on try ${source.attempts}; earlier reviews ended without a proposal)` : ""}.</p>`}
      ${result && html`
        <p className=${"verdict " + (result.passed ? "ok" : "bad")} role="status">
          ${result.passed ? `All ${checks.length} checks held.` : `${checks.length - held} of ${checks.length} checks failed.`}
        </p>`}
      <div className="rules">
        ${RULES.map((rule) => html`
          <article className="rule" key=${rule.group}>
            <h2>${rule.title}</h2>
            <p className="quiet">${rule.text}</p>
            ${result
              ? html`<ol className="guard-list">${checks.filter((c) => c.group === rule.group).map((c) => html`<${Check} key=${c.title} check=${c} />`)}</ol>`
              : html`<p className="placeholder">${running ? "Running…" : "Not run yet."}</p>`}
          </article>`)}
      </div>
      ${final && html`
        <p className=${"final " + (final.passed ? "ok" : "bad")}>
          <strong>${final.passed ? "Result:" : "Problem:"}</strong> ${final.outcome}. ${final.why}</p>`}
    </section>`;
}

function Check({ check }) {
  const b = check.before, a = check.after;
  const moved = b ? COUNTERS.filter(([key]) => b[key] !== a[key]) : [];
  const cashMoved = b && b.cash_cents !== a.cash_cents;
  const nothing = b && !moved.length && !cashMoved && !check.prices_changed;
  const ordered = b ? a.purchase_orders - b.purchase_orders : 0;
  return html`
    <li className=${"guard " + (check.passed ? "ok" : "bad")}>
      <div className="guard-head">
        <strong>${check.title}</strong>
        <span className=${"pill " + (check.passed ? "ok" : "bad")}>${check.passed ? "Held" : "Failed"}</span>
      </div>
      ${ordered > 0 && html`<p className="proof">${plural(ordered, "order")} placed once, not ${ordered * 2}. Cash charged once.</p>`}
      ${check.why && html`<p className="quiet">${check.why}</p>`}
      <p>${check.outcome}</p>
      ${b && html`<p className="chips">
        ${nothing && html`<span className="chip">Store unchanged</span>`}
        ${moved.map(([key, label]) => html`<span className="chip" key=${key}>${label} ${b[key]} → <strong>${a[key]}</strong></span>`)}
        ${cashMoved && html`<span className="chip">Cash ${money(b.cash_cents)} → <strong>${money(a.cash_cents)}</strong></span>`}
        ${!nothing && html`<span className="chip">${check.prices_changed ? "Approved prices applied" : "Prices unchanged"}</span>`}
      </p>`}
    </li>`;
}

// ---- Compare strategies -----------------------------------------------------------------
function Compare() {
  const [data, setData] = useState(null);
  const [chosen, setChosen] = useState(null);
  const [error, setError] = useState(null);

  const refresh = useCallback(async () => {
    try { setData(await request("comparison")); setError(null); }
    catch (e) { setError(e.message); }
  }, []);
  useEffect(() => { refresh(); }, [refresh]);
  const running = data?.job?.status === "running";
  useEffect(() => {
    if (!running) return undefined;
    const timer = setInterval(refresh, 2000);
    return () => clearInterval(timer);
  }, [running, refresh]);

  if (!data) return html`<p className="quiet">${error ?? "Loading…"}</p>`;
  const families = Object.keys(data.scenarios);
  // Until the merchant picks, show the situations of the last run (or all of them).
  const picked = chosen ?? (data.job ? families.filter((f) => data.job.episodes.some((e) => e.scenario === f)) : families);
  const arms = ARM_ORDER.filter((arm) => data.arms[arm]);
  const start = async (event) => {
    event.preventDefault();
    try { setData(await request("comparison", "POST", { scenarios: picked })); }
    catch (e) { setError(e.message); }
  };
  const toggle = (family) => setChosen(picked.includes(family) ? picked.filter((f) => f !== family) : [...picked, family]);
  const job = data.job;
  const badge = !job ? ["Not run", "muted"] : running ? [`Running ${job.done} of ${job.total}`, "warn"]
    : job.status === "completed" ? ["Complete", "ok"] : ["Finished with failures", "bad"];

  return html`
    <section aria-labelledby="compare-title">
      <header className="page-head">
        <div>
          <h1 id="compare-title">Compare strategies</h1>
          <p className="quiet">Run the same 28 days through each strategy. Every strategy sees the same demand.</p>
        </div>
        <span className=${"pill " + badge[1]}>${badge[0]}</span>
      </header>
      <form className="compare-form" onSubmit=${start}>
        <fieldset>
          <legend>Situations</legend>
          <div className="scenario-options">${families.map((family) => html`
            <label key=${family} className="scenario-option">
              <input type="checkbox" checked=${picked.includes(family)} disabled=${running} onChange=${() => toggle(family)} />
              <span>${data.scenarios[family].label}<small>${data.scenarios[family].detail}</small></span>
            </label>`)}
          </div>
        </fieldset>
        <div className="compare-run">
          <button className="button primary" type="submit" disabled=${running || !data.available || !picked.length}>
            ${running ? "Running…" : job ? "Run again" : "Run comparison"}</button>
          <small className="quiet">${!data.available ? "Comparison is not available on this server."
            : `${plural(picked.length * arms.length, "full run")}, about 2–3 minutes`
              + (arms.length < ARM_ORDER.length ? ". The AI strategies need PORTKEY_API_KEY in .env." : ".")}</small>
        </div>
      </form>
      ${error && html`<p className="notice error">${error}</p>`}
      ${job && html`<${CompareProgress} job=${job} scenarios=${data.scenarios} />`}
      ${job && !running && html`<${CompareResults} job=${job} scenarios=${data.scenarios} />`}
      ${data.reference && html`<${CompareReference} reference=${data.reference} />`}
    </section>`;
}

function CompareProgress({ job, scenarios }) {
  const order = Object.keys(scenarios);
  const episodes = [...job.episodes].sort((a, b) =>
    order.indexOf(a.scenario) - order.indexOf(b.scenario) || ARM_ORDER.indexOf(a.arm) - ARM_ORDER.indexOf(b.arm));
  const label = { queued: "Waiting", running: "Running…", failed: "Failed" };
  return html`
    <div className="progress">
      <div className="track" role="progressbar" aria-label="Comparison progress"
        aria-valuemin="0" aria-valuemax=${job.total} aria-valuenow=${job.done}>
        <span style=${{ width: `${(100 * job.done) / job.total}%` }}></span>
      </div>
      <ol className="episode-grid">${episodes.map((e) => html`
        <li key=${e.scenario + e.arm} className=${`episode ${e.status} arm-${e.arm}`} title=${e.error ?? undefined}>
          <strong>${ARMS[e.arm].label}</strong>
          <span>${scenarios[e.scenario].label}</span>
          <small>${e.status === "completed" && e.result?.profit_28d_usd != null
            ? `${usd(e.result.profit_28d_usd)} profit` : label[e.status] ?? e.status}</small>
        </li>`)}
      </ol>
    </div>`;
}

function CompareResults({ job, scenarios }) {
  const { arms: results, best_profit_arm: best } = job.summary;
  const present = ARM_ORDER.filter((arm) => results[arm]);
  if (!present.length) return html`<p className="notice error">No run finished. Hover a failed run to see why.</p>`;
  const done = job.episodes.filter((e) => e.status === "completed" && e.result?.profit_28d_usd != null);
  const max = Math.max(...done.map((e) => e.result.profit_28d_usd), 1);
  return html`
    <div className="results">
      <h2>Average per 28 days</h2>
      <div className="arm-cards">${present.map((arm) => {
        const r = results[arm];
        return html`
          <article key=${arm} className=${"arm-card arm-" + arm}>
            <header><h3>${ARMS[arm].label}</h3>${arm === best && html`<span className="pill ok">Most profit</span>`}</header>
            <p className="arm-profit">${usd(r.profit_usd)}</p>
            <p className="quiet">profit${r.profit_vs_fixed_usd != null ? `, ${signedUsd(r.profit_vs_fixed_usd)} vs fixed` : ""}</p>
            <dl className="arm-stats">
              <div><dt>In stock when asked</dt><dd>${percent.format(r.fill_rate)}</dd></div>
              <div><dt>Sales lost</dt><dd>${plural(Math.round(r.lost_units), "unit")}</dd></div>
              <div><dt>AI cost, all runs</dt><dd>${arm === "fixed" ? "$0" : modelCost(r.cost_usd)}</dd></div>
              <div><dt>Escalated to you</dt><dd>${r.escalations}</dd></div>
            </dl>
          </article>`;
      })}
      </div>

      <h2>Profit by situation</h2>
      <div className="bars">${Object.entries(scenarios).map(([family, info]) => {
        const rows = done.filter((e) => e.scenario === family);
        if (!rows.length) return null;
        return html`
          <div key=${family} className="bar-group">
            <p className="bar-label">${info.label}</p>
            ${present.map((arm) => {
              const e = rows.find((x) => x.arm === arm);
              if (!e) return null;
              const value = e.result.profit_28d_usd;
              return html`<div key=${arm} className="bar-row">
                <span className="bar-name">${ARMS[arm].label}</span>
                <span className="bar-track"><span className=${"bar arm-" + arm} style=${{ width: `${Math.max(0, (100 * value) / max)}%` }}></span></span>
                <span className="bar-value">${usd(value)}</span>
              </div>`;
            })}
          </div>`;
      })}
      </div>

      <details className="how">
        <summary>Every run</summary>
        <div className="table-scroll"><table className="compare-table">
          <thead><tr>${["Situation", "Strategy", "Profit", "In stock", "Lost units", "AI calls", "AI cost", "Time"].map((h) => html`<th key=${h} scope="col">${h}</th>`)}</tr></thead>
          <tbody>${Object.entries(scenarios).flatMap(([family, info]) => ARM_ORDER.map((arm) => {
            const e = job.episodes.find((x) => x.scenario === family && x.arm === arm);
            if (!e) return null;
            const r = e.result ?? {};
            return e.status !== "completed"
              ? html`<tr key=${family + arm}><td>${info.label}</td><td>${ARMS[arm].label}</td><td colSpan="6">Failed: ${e.error ?? "see evidence"}</td></tr>`
              : html`<tr key=${family + arm}>
                  <td>${info.label}</td><td>${ARMS[arm].label}</td><td>${usd(r.profit_28d_usd)}</td>
                  <td>${percent.format(r.fill_rate_28d)}</td><td>${decimal.format(r.lost_units_28d)}</td>
                  <td>${integer.format(r.model_calls ?? 0)}</td>
                  <td>${arm === "fixed" ? "$0" : modelCost(r.estimated_model_cost_usd)}</td>
                  <td>${decimal.format(r.elapsed_seconds)} s</td>
                </tr>`;
          }))}</tbody>
        </table></div>
        ${job.output && html`<p className="quiet">Saved in ${job.output}</p>`}
      </details>
    </div>`;
}

function CompareReference({ reference }) {
  return html`
    <details className="how reference">
      <summary>Full evaluation, ${integer.format(reference.episodes)} runs</summary>
      <p className="quiet">30 held-out situations, 3 repeats each. One live run is noisy; these averages are not.</p>
      <div className="table-scroll"><table className="compare-table">
        <thead><tr><th scope="col">Strategy</th><th scope="col">Profit</th><th scope="col">95% range</th><th scope="col">In stock</th><th scope="col">AI cost</th></tr></thead>
        <tbody>${ARM_ORDER.map((arm) => {
          const r = reference.arms[arm];
          return html`<tr key=${arm}><td>${ARMS[arm].label}</td><td>${usd(r.profit_usd)}</td>
            <td>${usd(r.profit_ci95[0])} to ${usd(r.profit_ci95[1])}</td><td>${percent.format(r.fill_rate)}</td>
            <td>${arm === "fixed" ? "$0" : usd(r.cost_usd)}</td></tr>`;
        })}</tbody>
      </table></div>
    </details>`;
}

ReactDOM.createRoot(document.getElementById("root")).render(html`<${App} />`);
