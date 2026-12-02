"use strict";

const $ = (id) => document.getElementById(id);
const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const number = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const names = {
  stockout_risk: "Stockout risk",
  supplier_delay: "Supplier delay",
  demand_spike: "Demand spike",
  overstock: "Excess inventory",
};
const states = {
  QUEUED: "Queued", LEASED: "Investigating", PROPOSED: "Ready for decision",
  NO_OP: "No change", ESCALATED: "Escalated", TIMED_OUT: "Timed out", FAILED: "Failed",
  PENDING: "Awaiting approval", APPROVED: "Approved", REJECTED: "Rejected",
  EXECUTED: "Executed", STALE: "Stale", EXPIRED: "Expired", FAILED_SAFE: "Stopped",
};
const tools = {
  get_store_snapshot: "Store snapshot", forecast_demand: "Demand forecast",
  compare_plans: "Plan comparison", validate_plan: "Policy validation",
  get_sales_history: "Sales history", get_supplier_status: "Supplier status",
  ask_inventory_specialist: "Ask inventory specialist", ask_pricing_specialist: "Ask pricing specialist",
  submit_recommendation: "Submit recommendation", submit_decision: "Submit decision",
};
const arms = {
  fixed: {
    label: "Fixed workflow",
    plan: "The fixed workflow will check the store snapshot, forecast demand, compare plans, and validate its recommendation.",
    running: "Running the fixed workflow…",
  },
  single_agent: {
    label: "Single agent",
    plan: "One language-model agent will choose its own tools (forecasts, sales history, supplier status, plan comparison), validate a plan, and submit a decision. It shares a budget of 6 model calls and 12 tool calls.",
    running: "The single agent is investigating through the model gateway. This can take up to a minute…",
  },
  multi_agent: {
    label: "Agent team",
    plan: "A supervisor agent will consult an inventory specialist and a pricing specialist, reconcile their recommendations into one validated plan, and submit a decision. The whole team shares one budget.",
    running: "The agent team is investigating through the model gateway. This can take up to a minute…",
  },
};
const roles = { main: "Agent", inventory: "Inventory specialist", pricing: "Pricing specialist" };
const integer = new Intl.NumberFormat("en-US");
const priority = { high: 0, medium: 1, low: 2 };
let state;
let busy = false;
let selectedAlert;

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function addRows(parent, pairs) {
  for (const [label, value] of pairs) {
    if (value === null || value === undefined) continue;
    const group = el("div");
    group.append(el("dt", label), el("dd", value));
    parent.append(group);
  }
}

function message(text, error = false) {
  const box = $("message");
  box.hidden = !text;
  box.textContent = text;
  box.classList.toggle("error", error);
}

async function request(path, method = "GET", payload) {
  const headers = { "X-Demo-Action": "merchant-sandbox" };
  if (payload !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch("/demo/" + path, {
    method, headers, body: payload === undefined ? undefined : JSON.stringify(payload),
    cache: "no-store",
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(typeof body.detail === "string" ? body.detail : "The sandbox could not complete the request.");
  }
  return response.json();
}

async function act(path, payload, working, success) {
  if (busy) return;
  const focused = document.activeElement;
  busy = true;
  if (state) renderControls();
  message(working);
  try {
    state = await request(path, "POST", payload);
    if (path === "reset") selectedAlert = undefined;
    message(success);
    render();
  } catch (error) {
    message(error.message, true);
    // A worker can fail after recording a durable state change.
    try { state = await request("state"); render(); } catch { /* Keep the visible error. */ }
  } finally {
    busy = false;
    if (state) renderControls();
    if (!focused?.isConnected) {
      const next = $("actions").querySelector("button:not(:disabled)");
      (next || $("advance")).focus();
    }
  }
}

function renderAlerts() {
  const host = $("alerts-content");
  const showAll = host.querySelector("details")?.open;
  host.replaceChildren();
  const alerts = [...state.alerts].sort((a, b) => priority[a.severity] - priority[b.severity]);
  if (!alerts.length) {
    host.append(el("p", "The monitor has no open alerts for this snapshot."));
    return;
  }
  const selected = alerts.find((alert) => alert.alert_id === selectedAlert) ?? alerts[0];
  selectedAlert = selected.alert_id;
  const evidence = selected.evidence;
  const card = el("div", undefined, "signal-details");
  card.append(el("h3", `${names[selected.alert_type]} · ${selected.sku}`));
  const stats = el("dl", undefined, "signal-metrics");
  addRows(stats, [
    ["Stock on hand", evidence.stock === undefined ? null : `${evidence.stock} units`],
    ["Forecast per day", evidence.forecast_daily_mean === undefined ? null : `${number.format(evidence.forecast_daily_mean)} units`],
    ["Estimated cover", evidence.covered_days == null ? null : `${evidence.covered_days} ${evidence.covered_days === 1 ? "day" : "days"}`],
    ["Supplier lead time", evidence.lead_time_days === undefined ? null : `${evidence.lead_time_days} days`],
    ["Published ETA", evidence.published_eta_day === undefined ? null : `Day ${evidence.published_eta_day}`],
    ["Recent sales", evidence.actual_units === undefined ? null : `${evidence.actual_units} units`],
    ["Expected sales", evidence.expected_units === undefined ? null : `${number.format(evidence.expected_units)} units`],
  ]);
  card.append(stats);
  if (evidence.inbound?.length) {
    card.append(el("p", evidence.inbound.map((order) => `${order.quantity} inbound on day ${order.eta_day}`).join(" · ")));
  }
  host.append(card);

  const list = el("div", undefined, "alert-list");
  list.setAttribute("aria-label", "Select an alert");
  for (const alert of alerts) {
    const button = el("button", undefined, "alert-select");
    button.type = "button";
    button.setAttribute("aria-pressed", String(selected.alert_id === alert.alert_id));
    const text = el("span", names[alert.alert_type]);
    text.append(el("small", alert.sku));
    button.append(text, el("span", alert.severity, "badge " + alert.severity));
    button.addEventListener("click", () => {
      selectedAlert = alert.alert_id;
      renderAlerts();
      host.querySelector('[aria-pressed="true"]')?.focus();
    });
    list.append(button);
  }
  if (alerts.length > 4) {
    const more = el("details");
    more.append(el("summary", `See all ${alerts.length} open alerts`));
    more.append(list);
    more.open = showAll ?? false;
    host.append(more);
  } else {
    host.append(list);
  }
}

function renderReview() {
  const host = $("review-content");
  host.replaceChildren();
  const { review, proposal } = state;
  const status = proposal?.status ?? review?.state;
  $("review-state").textContent = states[status] ?? "Scheduled reviews";
  $("review-state").className = "badge " + (["EXECUTED", "APPROVED", "NO_OP"].includes(status) ? "success" : "neutral");
  $("review-day").textContent = review ? `Day ${review.review_day} investigation` : "No investigation yet";
  if (!review) {
    host.append(el("p", "The monitor will queue a review on the next scheduled review day."));
    return;
  }
  if (["QUEUED", "LEASED"].includes(review.state)) {
    host.append(el("p", arms[state.arm].plan));
    return;
  }
  const outcome = el("div", undefined, "outcome-box");
  outcome.append(el("h3", "Recommendation"));
  outcome.append(el("p", review.outcome?.explanation ?? "The review ended without a completed recommendation."));
  if (review.last_error) outcome.append(el("p", `Review status: ${review.last_error}`));
  const usage = review.usage ?? {};
  if (usage.model_calls) {
    const parts = [
      `${usage.model_calls} model ${usage.model_calls === 1 ? "call" : "calls"}`,
      `${integer.format(usage.tool_calls ?? 0)} tool calls`,
      `${integer.format(usage.input_tokens ?? 0)} input tokens`,
      `${integer.format(usage.output_tokens ?? 0)} output tokens`,
    ];
    if (usage.delegations) parts.push(`${usage.delegations} specialist ${usage.delegations === 1 ? "consultation" : "consultations"}`);
    outcome.append(el("p", parts.join(" · "), "muted"));
  }
  host.append(outcome);

  if (proposal?.execution) {
    const receipt = proposal.execution;
    const box = el("div", undefined, "outcome-box");
    box.append(el("h3", "Execution receipt"));
    box.append(el("p", `Committed on day ${receipt.after.day} · Snapshot ${receipt.before.snapshot_version} to ${receipt.after.snapshot_version}`));
    const count = receipt.effects.new_orders.length;
    const summary = `${count} purchase ${count === 1 ? "order" : "orders"} created · Cash ${usd.format(receipt.after.cash_cents / 100)}`;
    box.append(el("p", summary), el("p", receipt.execution_id, "muted"));
    host.append(box);
  }
  if (proposal) {
    const validation = review.tools.find((tool) => tool.tool === "validate_plan");
    host.append(el("h3", `Action bundle · ${proposal.payload.actions.length} actions`));
    if (validation?.result.procurement_spend_cents !== undefined) {
      host.append(el("p", `Procurement spend: ${usd.format(validation.result.procurement_spend_cents / 100)}`, "muted"));
    }
    const actions = el("ul");
    for (const item of proposal.payload.actions) {
      const action = item.action_type === "set_price"
        ? `Set price to ${usd.format(item.price_cents / 100)}` : `Order ${item.quantity} units`;
      actions.append(el("li", `${action} · ${item.sku}`));
    }
    const details = el("details");
    details.open = proposal.status === "PENDING" || proposal.status === "APPROVED";
    details.append(el("summary", "Exact actions"), actions);
    host.append(details);
  }
  if (review.steps?.length) {
    const activity = el("details");
    activity.append(el("summary", `Agent activity (${review.steps.length} steps)`));
    const steps = el("ol", undefined, "agent-steps");
    for (const step of review.steps) {
      const role = state.arm === "multi_agent" && step.conv === "main" ? "Supervisor" : roles[step.conv.split(":")[0]] ?? step.conv;
      const item = el("li");
      item.append(el("strong", role), document.createTextNode(` · ${tools[step.name] ?? step.name}`));
      if (step.error) item.append(el("small", `Rejected: ${step.error}`, "step-error"));
      steps.append(item);
    }
    activity.append(steps);
    host.append(activity);
  }
  if (review.tools.length) {
    const evidence = el("details");
    evidence.append(el("summary", `Recorded tool evidence (${review.tools.length})`));
    for (const tool of review.tools) {
      const item = el("details");
      item.append(el("summary", tools[tool.tool] ?? tool.tool));
      item.append(el("p", tool.tool_call_id, "tool-id"));
      const output = el("pre", JSON.stringify(tool.result, null, 2), "tool-output");
      item.append(output);
      evidence.append(item);
    }
    host.append(evidence);
  }
}

function renderControls() {
  const { review, proposal, snapshot } = state;
  const status = proposal?.status;
  $("reset").disabled = busy;
  $("arm").disabled = busy;
  $("arm").value = state.arm;
  for (const option of $("arm").options) option.disabled = !state.arms?.[option.value];
  $("advance").disabled = busy || state.complete || !state.execution_enabled
    || ["QUEUED", "LEASED"].includes(review?.state) || ["PENDING", "APPROVED"].includes(status);
  $("advance").textContent = state.complete ? "Episode complete" : "Advance one day";
  $("advance").onclick = () => act("advance", { snapshot_version: snapshot.snapshot_version }, "Advancing the simulated day…", "Store advanced one day.");

  const buttons = $("actions");
  buttons.replaceChildren();
  function button(label, style, handler) {
    const node = el("button", label, "button " + style);
    node.type = "button";
    node.disabled = busy;
    node.addEventListener("click", handler);
    buttons.append(node);
  }
  if (review?.state === "QUEUED") {
    button("Run investigation", "primary", () => act("review", undefined, arms[state.arm].running, "Investigation finished."));
  }
  if (status === "PENDING") {
    for (const [decision, label, style, text] of [
      ["approve", "Approve bundle", "primary", "Proposal approved. Execute the approved bundle to apply it."],
      ["reject", "Reject", "secondary", "Proposal rejected."],
    ]) {
      button(label, style, () => act(`proposals/${proposal.proposal_id}/${decision}`,
        { payload_hash: proposal.payload_hash }, "Recording merchant decision…", text));
    }
  }
  if (status === "APPROVED") {
    button("Execute approved bundle", "primary", () => act("execute", undefined, "Applying the approved bundle…", "Approved actions committed."));
  }
}

function renderInventory() {
  const { products, inventory, suppliers, open_purchase_orders: orders } = state.snapshot;
  const pending = orders.filter((order) => order.status === "pending");
  const stock = new Map(inventory.map((item) => [item.sku, item.stock]));
  const leads = new Map(suppliers.map((supplier) => [supplier.supplier_id, supplier.lead_time_days]));
  $("inventory-meta").textContent = `${products.length} products · ${suppliers.length} suppliers`;
  $("inventory-content").replaceChildren(...products.map((product) => {
    const row = el("tr");
    const name = el("td", product.name);
    if (product.name !== product.sku) name.append(el("small", product.sku));
    const incoming = pending.filter((order) => order.sku === product.sku);
    const units = incoming.reduce((total, order) => total + order.quantity, 0);
    const inbound = el("td", units || "—");
    if (units) inbound.append(el("small", `Next ETA day ${Math.min(...incoming.map((order) => order.visible_eta_day))}`));
    row.append(name, el("td", stock.get(product.sku)), el("td", usd.format(product.price_cents / 100)),
      inbound, el("td", `${leads.get(product.supplier_id)} days`));
    return row;
  }));
}

function render() {
  const snapshot = state.snapshot;
  $("arm-label").textContent = arms[state.arm].label;
  $("hero-meta").textContent = state.complete ? "The simulated episode is complete." : "Simulated inventory and pricing";
  const day = Math.min(snapshot.day, state.total_days);
  $("day").textContent = `Day ${day}`;
  $("day-total").textContent = `of ${state.total_days}`;
  $("review-days").textContent = "Reviews on days " + state.review_days.join(", ");
  $("track").setAttribute("aria-valuemax", state.total_days);
  $("track").setAttribute("aria-valuenow", day);
  $("progress").style.width = `${100 * day / state.total_days}%`;
  $("cash").textContent = usd.format(snapshot.cash_cents / 100);
  $("stock").textContent = number.format(snapshot.inventory.reduce((total, item) => total + item.stock, 0));
  $("alert-count").textContent = state.alerts.length;
  $("order-count").textContent = snapshot.open_purchase_orders.filter((order) => order.status === "pending").length;
  renderAlerts();
  renderReview();
  renderControls();
  renderInventory();
}

$("reset").addEventListener("click", () => {
  if (window.confirm("Reset the demo store to day 1? This will clear this demo’s decisions and receipts.")) {
    act("reset", undefined, "Preparing a fresh demo store…", "Demo reset to day 1.");
  }
});
$("arm").addEventListener("change", (event) => {
  const arm = event.target.value;
  if (arm === state.arm) return;
  if (window.confirm(`Switch to the ${arms[arm].label.toLowerCase()}? This starts a fresh demo store at day 1.`)) {
    act("reset", { arm }, "Preparing a fresh demo store…", `Switched to the ${arms[arm].label.toLowerCase()}.`);
  } else {
    event.target.value = state.arm;
  }
});
function markNavigation() {
  const section = location.hash || "#main";
  for (const link of document.querySelectorAll(".rail nav a")) {
    if (link.hash === section) link.setAttribute("aria-current", "location");
    else link.removeAttribute("aria-current");
  }
}
window.addEventListener("hashchange", markNavigation);
markNavigation();
request("state").then((initial) => { state = initial; render(); })
  .catch((error) => message(error.message, true));
