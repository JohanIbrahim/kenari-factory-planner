"use strict";

const $ = (id) => document.getElementById(id);
const pane = $("pane");
const login = $("login-dialog");
const decisionDialog = $("decision-dialog");
const titles = {
  materials: ["Materials", "Inventory, dated requirements and purchase coverage."],
  jobs: ["Jobs", "Open work, routed progress and today’s station sequence."],
  machines: ["Machines", "Verified capacity for today and the next working days."],
  changes: ["Changes", "Inbox evidence, plan differences and approval decisions."],
};
const statusLabels = {
  ready: ["Draft · awaiting approval", "warning"],
  advisory: ["Advisory draft", "neutral"],
  rejected: ["Rejected draft", "danger"],
  submitting: ["Approved · submitting", "positive"],
  commit_uncertain: ["Submission unconfirmed", "danger"],
  refreshing: ["Replanning", "neutral"],
  unavailable: ["Planner unavailable", "danger"],
  finished: ["Run finished", "positive"],
};
const outcomeLabels = {
  pending: "Awaiting simulator response", queued: "Accepted · queued for close",
  executed: "Accepted · executed", stale: "Stale · no submission",
  already_submitted: "Auto slot already filled", upstream_rejected: "Simulator did not accept",
  uncertain: "Unconfirmed", not_sent: "Not sent",
  slot_occupied_unconfirmed: "Auto slot filled · write unconfirmed",
  day_advanced_unconfirmed: "Day advanced · write unconfirmed",
  operator_confirmed_not_applied: "Verified by operator as not applied", reset: "Simulator reset",
};
const number = new Intl.NumberFormat("en-MY", {maximumFractionDigits: 2});
const money = new Intl.NumberFormat("en-MY", {style: "currency", currency: "MYR"});
const prefs = {material: "", day: null, materialSearch: "", shortageOnly: false, jobSearch: "", eventScope: "current"};
let session = null;
let snapshot = null;
let rendered = null;
let pendingDecision = null;
let section = readSection();

function readSection() {
  const key = location.hash.slice(1);
  return Object.hasOwn(titles, key) ? key : "materials";
}

function node(tag, css = "", text = null) {
  const result = document.createElement(tag);
  if (css) result.className = css;
  if (text !== null) result.textContent = text;
  return result;
}

function badge(text, tone = "neutral") {
  return node("span", "badge " + tone, text);
}

function labelDay(day) { return day == null ? "—" : "Day " + day; }
function fmt(value) { return value == null ? "—" : number.format(value); }
function revisionLabel(value) { return value ? value.slice(0, 8) : "—"; }
function titleCase(value) { return value.charAt(0).toUpperCase() + value.slice(1).replaceAll("_", " "); }

function table(headers, label, css = "") {
  const wrap = node("div", "table-wrap " + css);
  const data = node("table", css === "timeline-wrap" ? "timeline" : "");
  data.setAttribute("aria-label", label);
  const head = node("thead");
  const header = node("tr");
  for (const text of headers) {
    const cell = node("th", "", text);
    cell.scope = "col";
    header.append(cell);
  }
  head.append(header);
  const body = node("tbody");
  data.append(head, body);
  wrap.append(data);
  return {wrap, body, header};
}

function row(body, values) {
  const result = node("tr");
  for (const value of values) result.append(value instanceof HTMLTableCellElement ? value : td(value));
  body.append(result);
  return result;
}

function td(value, css = "") {
  const cell = node("td", css);
  if (value instanceof Node) cell.append(value);
  else cell.textContent = value ?? "—";
  return cell;
}

function emptyTable(body, count, message) {
  const cell = td(message, "empty");
  cell.colSpan = count;
  row(body, [cell]);
}

function metricGrid(entries) {
  const grid = node("div", "metric-grid");
  for (const [label, value, tone] of entries) {
    const card = node("div", "metric " + (tone || ""));
    card.append(node("strong", "", fmt(value)), node("span", "", label));
    grid.append(card);
  }
  return grid;
}

function panel(title, subtitle = "") {
  const result = node("section", "panel");
  const head = node("div", "panel-head");
  const copy = node("div");
  copy.append(node("h2", "", title));
  if (subtitle) copy.append(node("p", "", subtitle));
  head.append(copy);
  result.append(head);
  return {result, head};
}

function reasons(items, empty) {
  if (!items.length) return node("p", "empty", empty);
  const list = node("ul", "reason-list");
  items.forEach((item) => list.append(node("li", "", item)));
  const body = node("div", "panel-body");
  body.append(list);
  return body;
}

function filterInput(id, placeholder, value) {
  const input = node("input");
  input.id = id;
  input.type = "search";
  input.placeholder = placeholder;
  input.setAttribute("aria-label", placeholder);
  input.value = value;
  return input;
}

function materialDetail(material, workspace) {
  if (!material) return node("p", "empty", "Choose a material to inspect its inventory.");
  const stack = node("div", "stack");
  const chart = panel(material.id, material.name);
  const picker = node("select");
  picker.id = "demand-day";
  picker.setAttribute("aria-label", "Demand driver day");
  if (!material.days.some((part) => part.day === prefs.day)) {
    prefs.day = material.first_firm_shortage ?? material.days[0]?.day;
  }
  for (const part of material.days) {
    const option = node("option", "", labelDay(part.day));
    option.value = part.day;
    option.title = workspace.calendar[part.day] || "";
    picker.append(option);
  }
  picker.value = prefs.day;
  chart.head.append(picker);
  const timeline = table(["Inventory", ...material.days.map((part) => labelDay(part.day))],
    "Daily inventory for " + material.id, "timeline-wrap");
  const measures = [
    ["Opening stock", "opening_stock"], ["Receipts", "receipts"], ["Held", "held"],
    ["Firm demand", "firm_demand"], ["Forecast demand", "forecast_demand"],
    ["Firm backlog", "firm_shortage"], ["Forecast backlog", "forecast_shortage"], ["Closing stock", "closing_stock"],
  ];
  for (const [name, key] of measures) {
    const r = node("tr");
    const title = node("th", "", name);
    title.scope = "row";
    r.append(title);
    for (const part of material.days) {
      const shortage = key.endsWith("_shortage") && part[key] > 0.000001;
      r.append(td(fmt(part[key]), "number" + (shortage ? " short" : "")));
    }
    timeline.body.append(r);
  }
  chart.result.append(timeline.wrap);
  const inbound = panel("Arrivals and proposed buys");
  const po = table(["Source", "Qty", "Promised", "Estimated"], "Arrivals for " + material.id);
  for (const receipt of material.receipts) {
    const entry = node("div", "value", receipt.id + " · " + receipt.supplier);
    const context = receipt.in_preview ? "Receipt confirmed in dry run" : receipt.delay_fact_ids.length
      ? "Delay notice " + receipt.delay_fact_ids.join(", ") : receipt.overdue ? "Overdue estimate" : "Open purchase order";
    entry.append(node("span", "secondary-text", context));
    row(po.body, [entry, td(fmt(receipt.qty), "number"), labelDay(receipt.promised_day), labelDay(receipt.estimated_day)]);
  }
  for (const buy of material.buys) {
    const entry = node("div", "value", buy.supplier);
    entry.append(node("span", "secondary-text", (buy.expedite ? "Proposed expedite · " : "Proposed buy · ")
      + money.format(buy.landed_cost)));
    row(po.body, [entry, td(fmt(buy.qty), "number"), labelDay(buy.promised_day), labelDay(buy.estimated_day)]);
  }
  if (!material.receipts.length && !material.buys.length) emptyTable(po.body, 4, "No open arrivals or proposed purchases.");
  inbound.result.append(po.wrap);
  const drivers = panel("Demand drivers");
  const detail = table(["Order / Product", "Consumes at", "Units", "Source"], "Demand drivers for " + material.id);
  drivers.result.append(detail.wrap);

  function selectDay() {
    prefs.day = Number(picker.value);
    detail.body.replaceChildren();
    const rows = material.drivers.filter((part) => part.day === prefs.day);
    for (const part of rows) {
      row(detail.body, [part.order ? part.order + " · " + part.product : part.product, part.station,
        td(fmt(part.qty), "number"), part.order ? (part.planned ? "Planned run" : "Firm requirement") : "Forecast"]);
    }
    if (!rows.length) emptyTable(detail.body, 4, "No demand scheduled on " + labelDay(prefs.day) + ".");
    const dayIndex = material.days.findIndex((part) => part.day === prefs.day) + 1;
    for (const tr of [timeline.header, ...timeline.body.rows]) {
      Array.from(tr.cells).forEach((cell, index) => cell.classList.toggle("selected-day", index === dayIndex));
    }
    requestAnimationFrame(() => {
      const cell = timeline.header.cells[dayIndex];
      if (cell) timeline.wrap.scrollLeft = Math.max(0, cell.offsetLeft - timeline.header.cells[0].offsetWidth);
    });
  }
  picker.addEventListener("change", selectDay);
  stack.append(chart.result, inbound.result, drivers.result);
  selectDay();
  return stack;
}

function materials(workspace) {
  const items = workspace.materials;
  pane.append(metricGrid([
    ["Materials with firm shortages", items.filter((item) => item.first_firm_shortage != null).length, "attention"],
    ["Open purchase orders", items.reduce((total, item) => total + item.receipts.length, 0)],
    ["Proposed purchases", items.reduce((total, item) => total + item.buys.length, 0)],
  ]));
  const grid = node("div", "grid");
  const catalog = panel("Material ledger", "Shortages reflect projected coverage with this draft.");
  const controls = node("div", "filters");
  const input = filterInput("material-search", "Search materials", prefs.materialSearch);
  const checkbox = node("input");
  checkbox.type = "checkbox";
  checkbox.checked = prefs.shortageOnly;
  const filter = node("label", "filter-label");
  filter.append(checkbox, " Firm shortages");
  controls.append(input, filter);
  catalog.head.append(controls);
  const list = table(["Material", "On hand", "Firm backlog from"], "Material inventory", "catalog-wrap");
  catalog.result.append(list.wrap);
  const detail = node("div");
  grid.append(catalog.result, detail);
  pane.append(grid);

  function redraw() {
    prefs.materialSearch = input.value;
    prefs.shortageOnly = checkbox.checked;
    const query = input.value.trim().toLowerCase();
    const filtered = items.filter((item) => (!checkbox.checked || item.first_firm_shortage !== null)
      && (item.id + " " + item.name).toLowerCase().includes(query));
    const selected = filtered.find((item) => item.id === prefs.material) || filtered[0];
    prefs.material = selected?.id || "";
    list.body.replaceChildren();
    filtered.forEach((item) => {
      const button = node("button", "row-select", item.id);
      button.type = "button";
      button.setAttribute("aria-pressed", String(item === selected));
      button.addEventListener("click", () => {
        prefs.material = item.id;
        redraw();
        list.body.querySelector('button[aria-pressed="true"]')?.focus();
      });
      const name = node("div");
      name.append(button, node("span", "secondary-text", item.name));
      const shortage = item.first_firm_shortage === null ? (item.first_firm_shortage_without_buys
        ? badge("Covered by buys", "positive") : "—") : badge(labelDay(item.first_firm_shortage), "danger");
      const tr = row(list.body, [name, td(fmt(item.stock), "number"), shortage]);
      if (item === selected) tr.setAttribute("aria-selected", "true");
    });
    if (!filtered.length) emptyTable(list.body, 3, "No materials match the filters.");
    detail.replaceChildren(materialDetail(selected, workspace));
  }
  input.addEventListener("input", redraw);
  checkbox.addEventListener("change", redraw);
  redraw();
}

function jobs(workspace) {
  const entries = workspace.jobs;
  pane.append(metricGrid([
    ["Open jobs", entries.length], ["Rush jobs", entries.filter((job) => job.rush).length],
    ["Jobs at risk", entries.filter((job) => job.risk).length, "attention"],
  ]));
  const queue = panel("Order queue");
  queue.result.classList.add("job-list");
  const input = filterInput("job-search", "Search jobs or products", prefs.jobSearch);
  queue.head.append(input);
  const jobTable = table(["Order", "Due", "Priority", "Routed WIP and planned good units", "Late risk"],
    "Open order queue", "catalog-wrap");
  queue.result.append(jobTable.wrap);
  pane.append(queue.result);
  function draw() {
    prefs.jobSearch = input.value;
    const query = input.value.trim().toLowerCase();
    const filtered = entries.filter((job) => (job.id + " " + job.product).toLowerCase().includes(query));
    jobTable.body.replaceChildren();
    for (const job of filtered) {
      const id = node("div", "value", job.id);
      id.append(node("span", "secondary-text", job.product + " · " + fmt(job.qty) + " units"));
      const priority = node("div");
      priority.append(badge(job.rush ? "Rush" : "Standard", job.rush ? "warning" : "neutral"),
        node("span", "secondary-text", money.format(job.penalty_per_day) + " / day late"));
      const route = node("div", "route");
      job.route.forEach((step) => {
        const chip = node("span", "route-step");
        chip.append(node("b", "", step.station), " " + fmt(step.wip), step.good ? " +" + fmt(step.good) : "");
        route.append(chip);
      });
      const risk = node("div", "job-reason");
      if (job.risk) {
        const status = {overdue: "Overdue", due_today: "Will miss today", at_risk: "At risk"};
        risk.append(badge(status[job.risk.severity], job.risk.severity === "at_risk" ? "warning" : "danger"),
          node("span", "secondary-text", fmt(job.risk.remaining) + " units remain. " + job.risk.reasons.join(" ")));
      } else {
        const last = job.route.at(-1);
        risk.append(badge(last.wip + last.good >= job.qty ? "Finishes in draft" : "No near-term risk flagged", "positive"));
      }
      row(jobTable.body, [id, labelDay(job.due), priority, route, risk]);
    }
    if (!filtered.length) emptyTable(jobTable.body, 5, "No jobs match the search.");
  }
  input.addEventListener("input", draw);
  draw();
  const stations = node("div", "machine-grid");
  for (const machine of workspace.machines) {
    const station = panel(machine.station + " runs", machine.name);
    const sequence = table(["Order", "Start", "Good", "Scrap"], "Runs at " + machine.station);
    const stationRuns = workspace.runs.filter((run) => run.station === machine.station);
    stationRuns.forEach((run) => row(sequence.body, [run.order, fmt(run.requested), fmt(run.done), fmt(run.scrapped || 0)]));
    if (!stationRuns.length) emptyTable(sequence.body, 4, "No runs in this draft.");
    station.result.append(sequence.wrap);
    stations.append(station.result);
  }
  pane.append(stations);
}

function machines(workspace) {
  const entries = workspace.machines;
  pane.append(metricGrid([
    ["Up", entries.filter((m) => m.status === "up").length],
    ["Degraded", entries.filter((m) => m.status === "degraded").length, "attention"],
    ["Down", entries.filter((m) => m.status === "down").length, "attention"],
  ]));
  const grid = node("div", "machine-grid");
  for (const item of entries) {
    const machine = panel(item.station + " · " + item.name);
    machine.head.append(badge(titleCase(item.status), item.status === "up" ? "positive"
      : item.status === "degraded" ? "warning" : "danger"));
    const content = node("div", "panel-body");
    const repair = item.status === "up" ? "Normal operation" : (item.return_day == null
      ? "Estimated return unknown" : "Estimated return " + labelDay(item.return_day));
    content.append(node("p", "machine-note", repair + (item.status !== item.briefing_status
      ? " · Briefing reports " + item.briefing_status : "")));
    const meter = node("progress");
    meter.max = Math.max(1, item.total);
    meter.value = item.used;
    meter.setAttribute("aria-label", item.station + " planned capacity usage");
    content.append(meter);
    const stats = node("div", "machine-metrics");
    for (const [name, value] of [["Planned", item.used], ["Remaining", item.remaining], ["Overtime", item.overtime]]) {
      const stat = node("div");
      stat.append(node("strong", "", fmt(value) + " min"), node("span", "secondary-text", name));
      stats.append(stat);
    }
    content.append(stats);
    machine.result.append(content);
    const projection = table(["Working day", "Capacity", "Basis"], "Capacity projection for " + item.station);
    const basis = {dry_run: "Dry run", notice: "Notice estimate", nominal: "Nominal", unknown: "Unconfirmed"};
    item.projections.forEach((point) => row(projection.body, [labelDay(point.day),
      td(point.minutes === null ? "Unknown" : fmt(point.minutes) + " min", "number"), basis[point.basis]]));
    machine.result.append(projection.wrap);
    grid.append(machine.result);
  }
  pane.append(grid);
}

function changes(workspace, state) {
  const grid = node("div", "grid");
  const left = node("div", "stack");
  const right = node("div", "stack");
  const diff = workspace.diff;
  const difference = panel("Before and after", diff ? "Compared with the previous verified " + labelDay(diff.from_day) + " draft." : "");
  const list = table(["Change", "Before", "After"], "Plan changes", "diff-wrap");
  for (const change of diff?.rows || []) {
    const entry = node("div", "value", change.item);
    entry.append(node("span", "secondary-text", change.kind));
    row(list.body, [entry, fmtChange(change.before, change.unit), fmtChange(change.after, change.unit)]);
  }
  if (!diff?.rows.length) emptyTable(list.body, 3, diff ? "The draft’s runs, overtime and purchases are unchanged."
    : "A comparison appears after the next verified draft.");
  difference.result.append(list.wrap);
  left.append(difference.result);
  const reasoning = panel("Planning reasons");
  const explanation = state.explanation || {};
  for (const [title, items] of [["Changes", explanation.changes], ["Production", explanation.runs], ["Purchases", explanation.purchases]]) {
    const details = node("details");
    details.open = title === "Changes";
    details.append(node("summary", "", title + " (" + (items?.length || 0) + ")"),
      reasons(items || [], "No " + title.toLowerCase() + " to explain."));
    const content = node("div", "panel-body");
    content.append(details);
    reasoning.result.append(content);
  }
  left.append(reasoning.result);
  const pending = panel("Approval and submission");
  const flags = explanation.approvals || [];
  pending.result.append(reasons(flags, "No additional review flags."));
  const decisions = table(["Day / Draft", "Decision", "Simulator"], "Decision history");
  for (const decision of state.decisions || []) {
    const label = labelDay(decision.day) + " · " + revisionLabel(decision.revision);
    row(decisions.body, [label, badge(titleCase(decision.decision),
      decision.decision === "approved" ? "positive" : "danger"),
    outcomeLabels[decision.simulator_outcome] || titleCase(decision.simulator_outcome)]);
  }
  if (!state.decisions?.length) emptyTable(decisions.body, 3, "No approval or rejection recorded.");
  pending.result.append(decisions.wrap);
  if (state.accepted) {
    const accepted = state.accepted;
    const content = node("div", "panel-body");
    const details = node("details");
    details.append(node("summary", "", "Simulator accepted · " + labelDay(accepted.day)));
    const lines = [outcomeLabels[accepted.outcome],
      accepted.plan.runs.length + " production runs · " + accepted.plan.purchases.length + " purchase lines",
      "Approved draft " + revisionLabel(accepted.revision)];
    if (accepted.actual) {
      const good = accepted.actual.runs.reduce((sum, run) => sum + run.done, 0);
      lines.push(fmt(good) + " good units across station runs · " + money.format(accepted.actual.cost_so_far) + " cost to date");
    }
    const overtime = Object.entries(accepted.plan.overtime);
    if (overtime.length) lines.push("Overtime · " + overtime.map(([station, mins]) => station + " " + fmt(mins) + " min").join(", "));
    details.append(reasons(lines, ""));
    const runDetails = node("details");
    runDetails.append(node("summary", "", "Accepted runs"));
    const acceptedRuns = table(["Order", "Station", "Start", "Good"], "Simulator accepted runs", "diff-wrap");
    for (const run of accepted.actual?.runs || accepted.plan.runs) {
      row(acceptedRuns.body, [run.order, run.station, fmt(run.requested ?? run.qty), fmt(run.done)]);
    }
    if (!accepted.plan.runs.length) emptyTable(acceptedRuns.body, 4, "No production runs were accepted.");
    runDetails.append(acceptedRuns.wrap);
    const buyDetails = node("details");
    buyDetails.append(node("summary", "", "Accepted purchases"));
    const acceptedBuys = table(["Material", "Supplier", "Qty", "Promised"], "Simulator accepted purchases", "diff-wrap");
    for (const buy of accepted.actual?.purchases || accepted.plan.purchases) {
      row(acceptedBuys.body, [buy.material, buy.supplier, fmt(buy.qty), labelDay(buy.arrival_day)]);
    }
    if (!accepted.plan.purchases.length) emptyTable(acceptedBuys.body, 4, "No purchases were accepted.");
    buyDetails.append(acceptedBuys.wrap);
    details.append(runDetails, buyDetails);
    content.append(details);
    pending.result.append(content);
  }
  right.append(pending.result);
  const events = panel("Inbox evidence");
  const filter = node("select");
  filter.id = "event-scope";
  filter.setAttribute("aria-label", "Inbox evidence filter");
  filter.append(new Option("Current or active", "current"), new Option("Run history", "all"));
  filter.value = prefs.eventScope;
  events.head.append(filter);
  const eventList = node("div");
  events.result.append(eventList);
  function drawEvents() {
    prefs.eventScope = filter.value;
    eventList.replaceChildren();
    const rows = workspace.events.filter((event) => prefs.eventScope === "all" || event.status !== "recorded"
      || event.sources.some((source) => source.day === state.day));
    for (const event of rows) {
      const record = node("article", "event");
      const head = node("div", "event-head");
      head.append(node("strong", "", titleCase(event.kind) + " · " + event.id),
        badge(titleCase(event.status), event.status === "review" ? "warning" : "neutral"),
        badge(titleCase(event.confidence) + " confidence"));
      record.append(head);
      if (event.start !== null) {
        const window = event.end === null ? "From " + labelDay(event.start) : labelDay(event.start) + " – " + labelDay(event.end);
        record.append(node("p", "secondary-text", window));
      }
      if (event.unknowns.length) record.append(node("p", "secondary-text", "Unknown fields include " + event.unknowns.join(", ").replaceAll("_", " ")));
      for (const source of event.sources) {
        const quote = node("blockquote");
        quote.append(node("span", "source", source.id + " · " + labelDay(source.day)), source.evidence || "Evidence withheld.");
        record.append(quote);
      }
      eventList.append(record);
    }
    if (!rows.length) eventList.append(node("p", "empty", "No inbox events in this view."));
  }
  filter.addEventListener("change", drawEvents);
  drawEvents();
  right.append(events.result);
  grid.append(left, right);
  pane.append(grid);
}

function fmtChange(change, unit) {
  return typeof change === "number" ? fmt(change) + (unit ? " " + unit : "") : (change || "—");
}

function banner(message, error = false) {
  const bar = $("status-message");
  bar.hidden = !message;
  bar.classList.toggle("is-error", error);
  bar.textContent = message || "";
}

function renderHeader() {
  const [name, description] = titles[section];
  $("pane-title").textContent = name;
  $("pane-description").textContent = description;
  document.querySelectorAll("[data-pane]").forEach((button) => {
    if (button.dataset.pane === section) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
  const state = snapshot;
  $("sim-day").textContent = state?.day == null ? "Day —" : labelDay(state.day);
  $("mode").hidden = !state?.mode;
  $("mode").textContent = (state?.mode === "auto" ? "Auto mode" : "Manual mode");
  $("role").hidden = !state?.role;
  $("role").textContent = state?.role ? titleCase(state.role) : "";
  $("connection").textContent = state?.stream_connected ? "Simulator live" : session ? "Reconnecting" : "Offline";
  $("connection").classList.toggle("live", Boolean(state?.stream_connected));
  const [status, tone] = statusLabels[state?.status] || ["Signed out", "neutral"];
  $("plan-state").textContent = status;
  $("plan-state").className = "badge " + tone;
  $("plan-label").textContent = state?.revision ? "Draft " + revisionLabel(state.revision)
    : session ? (state?.status === "finished" ? "Simulation complete" : "Waiting for a verified draft")
      : "Sign in to open the workspace";
  $("plan-detail").textContent = state?.next_action || (state?.last_commit
    ? labelDay(state.last_commit.day) + " · " + (outcomeLabels[state.last_commit.outcome] || titleCase(state.last_commit.outcome))
    : state?.model_fallback ? "Inbox extracted with local rules" : state?.scenario ? titleCase(state.scenario) : "");
  $("actions").hidden = state?.role !== "approver" || !state?.submit_allowed;
  $("refresh").disabled = !session;
  $("session-button").textContent = session ? "Sign out" : "Sign in";
  $("sim-date").textContent = state?.workspace?.calendar?.[state.day] || (state?.scenario ? titleCase(state.scenario) : "");
  $("projection-window").textContent = state?.workspace && section === "materials" ? "Through " + labelDay(state.workspace.through_day) : "";
  checkDecision();
}

function render() {
  renderHeader();
  const state = snapshot;
  const workspace = state?.workspace;
  const version = state?.version ?? -1;
  const key = [section, version, state?.revision, state?.status, Boolean(session)].join("|");
  if (rendered === key) return;
  rendered = key;
  const focus = document.activeElement?.id;
  pane.replaceChildren();
  if (!workspace) {
    const message = state?.status === "unavailable" ? "The planner will retry when the simulator is reachable."
      : !session ? "Sign in to view the simulator and current draft."
        : state?.status === "finished" ? "No production days remain." : "A new draft is being checked against the simulator.";
    pane.append(node("p", "panel empty", message));
    return;
  }
  if (section === "materials") materials(workspace);
  if (section === "jobs") jobs(workspace);
  if (section === "machines") machines(workspace);
  if (section === "changes") changes(workspace, state);
  if (focus && $(focus)?.closest("#pane")) $(focus).focus({preventScroll: true});
}

async function request(path, active, options = {}) {
  const headers = {Authorization: "Bearer " + active.token};
  if (options.body) headers["Content-Type"] = "application/json";
  return fetch(path, {...options, headers, signal: active.controller.signal, cache: "no-store"});
}

async function synchronize(active) {
  active.refreshNeeded = true;
  if (active.reading) return;
  active.reading = true;
  try {
    while (active.refreshNeeded && session === active) {
      active.refreshNeeded = false;
      const response = await request("/workspace", active);
      if (response.status === 401) {
        signOut();
        return;
      }
      if (!response.ok) throw new Error("Workspace unavailable");
      const next = await response.json();
      if (session !== active) return;
      snapshot = next;
      render();
    }
  } catch (error) {
    if (!active.controller.signal.aborted) banner("Could not load the workspace. Waiting for a connection.", true);
  } finally {
    active.reading = false;
  }
}

async function listen(active) {
  while (!active.controller.signal.aborted) {
    try {
      const response = await request("/updates", active);
      if (response.status === 401) {
        signOut();
        return;
      }
      if (!response.ok || !response.body) throw new Error("Updates unavailable");
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = "";
      try {
        while (true) {
          const {value, done} = await reader.read();
          if (done) break;
          buffer += value;
          const frames = buffer.split("\n\n");
          buffer = frames.pop();
          if (frames.some((frame) => frame.startsWith("data:"))) synchronize(active);
        }
      } finally {
        reader.releaseLock();
      }
    } catch (error) {
      if (active.controller.signal.aborted) return;
    }
    await new Promise((resolve) => setTimeout(resolve, 750));
    if (!active.controller.signal.aborted) synchronize(active);
  }
}

function signOut() {
  session?.controller.abort();
  session = null;
  snapshot = null;
  rendered = null;
  pendingDecision = null;
  prefs.jobSearch = "";
  prefs.materialSearch = "";
  prefs.material = "";
  if (decisionDialog.open) decisionDialog.close();
  $("access-token").value = "";
  $("login-error").hidden = true;
  banner(null);
  render();
  if (!login.open) login.showModal();
}

function openDecision(action) {
  if (!snapshot?.submit_allowed || snapshot.role !== "approver") return;
  pendingDecision = {action, revision: snapshot.revision, day: snapshot.day, working: false, error: ""};
  $("decision-title").textContent = action === "commit" ? "Approve and submit this draft?" : "Reject this draft?";
  $("decision-copy").textContent = action === "commit"
    ? "Submit " + labelDay(snapshot.day) + " draft " + revisionLabel(snapshot.revision) + " to the simulator."
    : "Keep " + labelDay(snapshot.day) + " draft " + revisionLabel(snapshot.revision) + " out of the simulator.";
  const flags = $("decision-flags");
  flags.replaceChildren();
  if (action === "commit") snapshot.explanation.approvals.forEach((flag) => flags.append(node("li", "", flag)));
  flags.hidden = !flags.childElementCount;
  const confirm = $("confirm-decision");
  confirm.textContent = action === "commit" ? "Approve & submit" : "Reject draft";
  confirm.className = "button " + (action === "commit" ? "primary" : "danger-action");
  checkDecision();
  decisionDialog.showModal();
  $("cancel-decision").focus();
}

function checkDecision() {
  if (!pendingDecision) return;
  const stale = pendingDecision.revision !== snapshot?.revision || !snapshot?.submit_allowed;
  const error = $("decision-error");
  error.textContent = pendingDecision.error || (stale && !pendingDecision.working
    ? "This revision was superseded. Review the current draft before deciding." : "");
  error.hidden = !error.textContent;
  $("confirm-decision").disabled = stale || pendingDecision.working;
  $("cancel-decision").disabled = pendingDecision.working;
}

$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.target.querySelector("button");
  const active = {token: $("access-token").value.trim(), controller: new AbortController()};
  button.disabled = true;
  $("login-error").hidden = true;
  try {
    const response = await request("/workspace", active);
    if (response.status === 401) throw new Error("The access token was not accepted.");
    if (!response.ok) throw new Error("The planner service is unavailable.");
    snapshot = await response.json();
    session = active;
    $("access-token").value = "";
    login.close();
    render();
    listen(active);
  } catch (error) {
    $("login-error").textContent = error.message || "Could not sign in.";
    $("login-error").hidden = false;
  } finally {
    button.disabled = false;
  }
});
login.addEventListener("cancel", (event) => event.preventDefault());
$("session-button").addEventListener("click", signOut);
$("refresh").addEventListener("click", async () => {
  const active = session;
  if (!active) return;
  try {
    const response = await request("/refresh", active, {method: "POST"});
    if (!response.ok) throw new Error();
    banner("Refreshing the briefing.");
    synchronize(active);
  } catch (error) {
    if (session === active) banner("The refresh request failed.", true);
  }
});
document.querySelectorAll("[data-pane]").forEach((button) => button.addEventListener("click", () => {
  section = button.dataset.pane;
  history.replaceState(null, "", "#" + section);
  render();
}));
window.addEventListener("hashchange", () => { section = readSection(); render(); });
$("approve").addEventListener("click", () => openDecision("commit"));
$("reject").addEventListener("click", () => openDecision("reject"));
$("cancel-decision").addEventListener("click", () => decisionDialog.close());
decisionDialog.addEventListener("close", () => { pendingDecision = null; });
decisionDialog.addEventListener("cancel", (event) => {
  if (pendingDecision?.working) event.preventDefault();
});
$("confirm-decision").addEventListener("click", async () => {
  const decision = pendingDecision;
  const active = session;
  if (!decision || !active || decision.working || decision.revision !== snapshot?.revision
      || !snapshot.submit_allowed) return;
  decision.working = true;
  checkDecision();
  try {
    const response = await request("/" + decision.action, active,
      {method: "POST", body: JSON.stringify({revision: decision.revision})});
    const result = await response.json();
    if (session !== active) return;
    if (!response.ok) {
      const stale = response.status === 409;
      decision.error = stale ? "This revision is no longer actionable. Review the latest draft."
        : result.outcome === "uncertain" ? "The simulator result is unconfirmed. Do not resubmit."
          : "The decision could not be completed.";
      return;
    }
    decisionDialog.close();
    banner(decision.action === "reject" ? "Draft rejected. Nothing was sent to the simulator."
      : outcomeLabels[result.outcome] || "Approval recorded.");
  } catch (error) {
    if (session === active) decision.error = "The decision response was interrupted. Check the latest submission status.";
  } finally {
    decision.working = false;
    checkDecision();
    synchronize(active);
  }
});

render();
login.showModal();
