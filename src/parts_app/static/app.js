/* Stable row IDs govern selection and edits; sorting never changes procedure targets. */
const $ = (id) => document.getElementById(id);
let data = { rows: [], runs: [], jobs: [], events: [] };
let project = "",
  active = "",
  anchor = "",
  descending = false,
  sortColumn = "reference",
  detailRevision = "";
const selected = new Set();
let lastRefresh = 0;
let supplier = "tme";
let refreshSequence = 0;
const supplierName = () => (supplier === "jlcpcb" ? "JLCPCB" : "TME");
let runRenderKey = "";
let activityExpanded = false;
async function api(path, options = {}) {
  const response = await fetch(path, options);
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || "Request failed.");
  return body;
}
const json = (body, method = "POST") => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});
function safe(action) {
  return async (...args) => {
    try {
      $("error").textContent = "";
      await action(...args);
    } catch (error) {
      $("error").textContent = error.message;
    }
  };
}
function node(tag, text = "") {
  const element = document.createElement(tag);
  element.textContent = text;
  return element;
}
function button(text, action) {
  const element = node("button", text);
  element.onclick = safe(async () => {
    element.disabled = true;
    element.setAttribute("aria-busy", "true");
    try {
      await action();
    } finally {
      element.disabled = false;
      element.removeAttribute("aria-busy");
    }
  });
  return element;
}
function visible() {
  return data.rows
    .filter(
      (row) =>
        row.project === project &&
        JSON.stringify(row).toLowerCase().includes($("filter").value.toLowerCase()),
    )
    .sort(compareRows);
}
function numberOrNull(value) {
  if (value == null || String(value).trim() === "") return null;
  const number = Number(value);
  return Number.isFinite(number) && number >= 0 ? number : null;
}
function commercial(row) {
  const usd = supplier === "jlcpcb";
  const product = row.evidence?.product || {};
  const unit = numberOrNull(
    row.fields[usd ? "JLCPCB Unit Price USD" : "Unit Price PLN"] ??
      product[usd ? "unit_price" : "unit_price_pln"],
  );
  const total = numberOrNull(
    row.fields[usd ? "JLCPCB Line Total USD" : "Line Total PLN"] ??
      product[usd ? "line_total" : "line_total_pln"],
  );
  return row.selection ? { unit, total } : { unit: null, total: null };
}
function sortValue(row) {
  const values = {
    reference: row.fields.Reference,
    value: `${row.fields.Value || ""} ${row.fields.Footprint || ""}`,
    selection: row.selection,
    review: row.review || "Not reviewed",
    checks: row.compatibility,
    quantity: numberOrNull(row.fields["Final Item Count"]),
    ...commercial(row),
  };
  return values[sortColumn];
}
function compareRows(a, b) {
  const left = sortValue(a);
  const right = sortValue(b);
  if (left == null || right == null) {
    if (left !== right) return left == null ? 1 : -1;
  } else {
    const order =
      typeof left === "number"
        ? left - right
        : String(left).localeCompare(String(right), undefined, { numeric: true });
    if (order) return (descending ? -1 : 1) * order;
  }
  return a.position - b.position || a.id.localeCompare(b.id);
}
function formatCost(value) {
  return value === null
    ? "—"
    : value.toLocaleString(undefined, {
        minimumFractionDigits: 2,
        maximumFractionDigits: 6,
      });
}

async function refresh() {
  const expected = supplier;
  const sequence = ++refreshSequence;
  const result = await api(`/api/state?supplier=${expected}`);
  if (expected !== supplier || sequence !== refreshSequence) return;
  data = result;
  lastRefresh = Date.now();
  const projects = [...new Set(data.rows.map((row) => row.project))];
  if (!projects.includes(project)) project = projects.at(-1) || "";
  $("project").replaceChildren(
    ...projects.map((id, index) => {
      const option = node(
        "option",
        `BOM ${index + 1} · ${data.rows.filter((r) => r.project === id).length} rows`,
      );
      option.value = id;
      return option;
    }),
  );
  $("project").value = project;
  render();
}
function updateTableLayout() {
  $("supplier-heading").textContent = `${supplierName()} selection`;
  const currency = supplier === "jlcpcb" ? "USD" : "PLN";
  $("unit-heading").textContent = `Item cost (${currency})`;
  $("total-heading").textContent = `Total cost (${currency})`;
  const detailsOpen = data.rows.some((row) => row.id === active && row.project === project);
  $("detail").hidden = !detailsOpen;
  document.querySelector(".layout").classList.toggle("details-open", detailsOpen);
  for (const header of document.querySelectorAll("[data-sort]")) {
    header.parentElement.setAttribute(
      "aria-sort",
      header.dataset.sort === sortColumn ? (descending ? "descending" : "ascending") : "none",
    );
  }
}
function render() {
  updateTableLayout();
  $("procedure").querySelector('[value="search"]').textContent = `Search ${supplierName()}`;
  const rows = visible();
  $("rows").replaceChildren();
  for (const row of rows) {
    const tr = node("tr");
    const checkCell = node("td");
    const check = node("input");
    check.type = "checkbox";
    check.checked = selected.has(row.id);
    check.setAttribute("aria-label", `Select ${row.fields.Reference}`);
    check.onclick = (event) => {
      const range =
        event.shiftKey && anchor
          ? rows.slice(
              Math.min(
                rows.findIndex((r) => r.id === anchor),
                rows.indexOf(row),
              ),
              Math.max(
                rows.findIndex((r) => r.id === anchor),
                rows.indexOf(row),
              ) + 1,
            )
          : [row];
      for (const item of range) {
        if (check.checked) selected.add(item.id);
        else selected.delete(item.id);
      }
      anchor = row.id;
      render();
    };
    checkCell.append(check);
    tr.append(checkCell);
    const ref = node("td");
    ref.append(
      button(row.fields.Reference, () => {
        active = row.id;
        render();
      }),
    );
    ref.className = "reference";
    ref.firstChild.title = row.fields.Reference;
    const job = data.jobs.find(
      (item) => item.row_id === row.id && ["running", "queued", "interrupted"].includes(item.state),
    );
    if (job) {
      const state = node("small", job.state === "running" ? "↻ Working" : "Ⅱ Queued");
      state.className = "row-progress";
      ref.append(state);
    }
    tr.append(ref);
    const value = node("td", row.fields.Value);
    value.append(node("small", row.fields.Footprint));
    tr.append(value);
    tr.append(
      node("td", row.selection || "—"),
      node("td", row.review ? row.review.replaceAll("_", " ") : "Not reviewed"),
      node("td"),
    );
    tr.lastChild.append(badge(row.compatibility));
    const costs = commercial(row);
    for (const value of [
      row.fields["Final Item Count"],
      formatCost(costs.unit),
      formatCost(costs.total),
    ]) {
      const cell = node("td", value);
      cell.className = "supplemental numeric";
      tr.append(cell);
    }
    tr.onclick = (event) => {
      if (event.target.closest("input, button, a")) return;
      active = row.id;
      render();
    };
    if (row.id === active) tr.classList.add("active-row");
    $("rows").append(tr);
  }
  $("selection").textContent = `${selected.size} selected`;
  $("export").href = `/api/export/${project}.csv`;
  $("basket").disabled = !project || $("basket").getAttribute("aria-busy") === "true";
  renderRuns();
  void prefetchProducts();
  $("events").textContent = data.events
    .map(
      (event) =>
        `${event.created} ${event.kind}\n${JSON.stringify(JSON.parse(event.payload), null, 2)}`,
    )
    .join("\n\n");
  if (!document.querySelector("#detail input:focus, #detail textarea:focus")) detail();
}
const productCache = new Map();
const productRequests = new Map();
const productTimes = new Map();
const productErrors = new Map();
const productKey = (row) => `${row.id}:${row.selection}:${row.fields["Final Item Count"]}`;
const statusText = {
  pass: "✓ Pass",
  attention: "⚠ Attention",
  fail: "✕ Fail",
  not_checked: "Not checked",
  unknown: "⚠ Attention",
  not_applicable: "— Not applicable",
};
function badge(status) {
  const item = node("span", statusText[status] || status);
  item.className = `badge ${status === "unknown" ? "attention" : status}`;
  return item;
}
function propertyTable(entries) {
  const table = node("table");
  table.className = "properties";
  const body = node("tbody");
  for (const [name, value] of entries) {
    const row = node("tr");
    const label = node("th", name);
    label.scope = "row";
    const cell = node("td");
    if (typeof value === "string" && /^https?:\/\//.test(value))
      cell.append(externalLink(value, "Open document"));
    else
      cell.textContent =
        value === null || value === undefined || value === "" ? "—" : String(value);
    row.append(label, cell);
    body.append(row);
  }
  table.append(body);
  return table;
}
function externalLink(url, title) {
  const link = node("a", title);
  if (/^https?:\/\//.test(url || "")) link.href = url;
  link.target = "_blank";
  link.rel = "noreferrer";
  return link;
}
async function loadProduct(row) {
  const key = productKey(row);
  if (!row.selection || productRequests.has(key)) return;
  if (productCache.has(key) && Date.now() - productTimes.get(key) < 900000) return;
  const pending = api(`/api/rows/${row.id}/product`)
    .then((result) => {
      productCache.set(key, result.product);
      productTimes.set(key, Date.now());
      productErrors.delete(key);
    })
    .catch((error) => {
      productErrors.set(key, error.message);
    })
    .finally(() => {
      productRequests.delete(key);
      if (active === row.id) renderProduct(row);
    });
  productRequests.set(key, pending);
  if (active === row.id) renderProduct(row);
  await pending;
}
let prefetching = false;
async function prefetchProducts() {
  if (prefetching) return;
  prefetching = true;
  try {
    const candidates = visible()
      .filter((row) => row.selection)
      .slice(0, 5);
    for (const row of candidates) {
      if (!productErrors.has(productKey(row))) await loadProduct(row);
    }
  } finally {
    prefetching = false;
  }
}
function renderProduct(row) {
  const panel = $("supplier");
  if (!panel || panel.dataset.key !== productKey(row)) return;
  panel.replaceChildren(node("h3", `${supplierName()} selected component`));
  if (!row.selection) {
    panel.append(node("p", "No component selected."));
    return;
  }
  const key = productKey(row);
  const product = productCache.get(key) || row.evidence.product;
  const error = productErrors.get(key);
  if (productRequests.has(key))
    panel.append(node("p", `↻ Loading current ${supplierName()} data…`));
  if (error) {
    panel.append(
      node("p", `Could not refresh ${supplierName()} data: ${error}`),
      button("Retry loading", () => loadProduct(row)),
    );
  }
  if (!product) return;
  if (!productCache.has(key)) panel.append(node("small", "Showing the saved supplier snapshot."));
  panel.append(externalLink(product.product_url, `Open ${supplierName()} product & datasheets ↗`));
  panel.append(
    propertyTable([
      ["Supplier part", product.symbol],
      ["Description", product.description],
      ["Manufacturer part number", (product.manufacturer_part_numbers || []).join(", ")],
      ...(row.supplier === "jlcpcb"
        ? [
            ["Library type", product.library_type?.replaceAll("_", " ")],
            ["Assembly service", product.pcba_type],
            ["Unit price, USD", product.unit_price],
            ["Parts total, USD", product.parts_total],
            ["Loading fee per distinct part, USD", product.setup_fee],
            ["Line total incl. loading, USD", product.line_total],
            ["Available order quantity", product.available_quantity],
          ]
        : [
            ["Unit price, PLN", product.unit_price_pln],
            ["Order total, PLN", product.line_total_pln],
          ]),
      ["Order quantity", product.order_quantity],
      ["Stock quantity", product.stock_quantity],
      ...(product.parameters || []).map((parameter) => [
        parameter.name,
        (parameter.values || []).map((value) => value.value).join(", "),
      ]),
    ]),
  );
  if (row.supplier === "jlcpcb")
    panel.append(
      node(
        "small",
        "Line estimates include the loading fee. CSV totals charge it once when multiple rows use the same C-number.",
      ),
    );
  if (product.attention_note) panel.append(node("p", product.attention_note));
  if (product.photo_url?.startsWith("https://")) {
    const photo = node("img");
    photo.src = product.photo_url;
    photo.alt = product.symbol;
    photo.className = "product-photo";
    panel.append(photo);
  }
}
function renderChecklist(row, panel) {
  const heading = node("h3", "Agent compatibility checks");
  heading.append(badge(row.compatibility));
  panel.append(heading);
  const validation = row.validation;
  if (!validation) {
    panel.append(node("p", "Run validation to get a compatibility checklist."));
    return;
  }
  panel.append(node("p", validation.comment));
  panel.append(
    node(
      "small",
      "Pass: applicable checks passed. Attention: unresolved checks. Fail: a conflict was found. Not-applicable checks are ignored; approval is your decision.",
    ),
  );
  const table = node("table");
  table.className = "checklist";
  const head = node("tr");
  for (const label of ["Check / requirement", "Status", "Agent comment"])
    head.append(node("th", label));
  const thead = node("thead");
  thead.append(head);
  table.append(thead);
  const body = node("tbody");
  for (const check of validation.checks || []) {
    const tr = node("tr");
    const requirement = node(
      "td",
      check.category === "polarity_pinout" ? "Pinout" : check.category.replaceAll("_", " "),
    );
    requirement.append(node("small", check.requirement));
    const outcome = node("td");
    outcome.append(badge(check.outcome));
    const comment = node(
      "td",
      check.evidence
        .replace(
          /(?:product\.)?mapping(?:\.[\w-]+)?:\s*\[\[.*?\]\]/g,
          "Footprint mapping: recorded constraints checked",
        )
        .replaceAll("product.parameters.", "")
        .replaceAll("deterministic_value_check.outcome", "Value comparison")
        .replaceAll("product.", `${supplierName()} `)
        .replaceAll("bom.", "KiCad "),
    );
    if (check.sources?.length)
      comment.append(
        node(
          "small",
          `Sources: ${check.sources.map((source) => source.replace("product.parameters.", `${supplierName()}: `).replace("bom.", "KiCad: ").replace("product.", `${supplierName()}: `)).join(", ")}`,
        ),
      );
    tr.append(requirement, outcome, comment);
    body.append(tr);
  }
  table.append(body);
  panel.append(table);
  if (validation.citation_notes?.length) {
    const details = node("details");
    details.append(node("summary", "Evidence reference notes"));
    details.append(
      node(
        "p",
        "Citation formatting issues are listed here; missing evidence appears in the checklist.",
      ),
    );
    const list = node("ul");
    for (const text of validation.citation_notes) list.append(node("li", text));
    details.append(list);
    panel.append(details);
  }
  const uncertainties = (validation.uncertainties || []).filter(
    (text) => !text.startsWith("Application confidence cap:"),
  );
  if (uncertainties.length) {
    panel.append(node("h4", "Evidence notes & uncertainties"));
    const list = node("ul");
    for (const text of uncertainties) list.append(node("li", text));
    panel.append(list);
  }
}
function duration(seconds) {
  const elapsed = Math.max(0, Math.floor(seconds));
  return elapsed < 60 ? `${elapsed}s` : `${Math.floor(elapsed / 60)}m ${elapsed % 60}s`;
}
function clock(start, end = null) {
  const item = node("span");
  if (start) {
    item.dataset.clock = start;
    if (end) item.dataset.end = end;
    item.textContent = duration((end || Date.now() / 1000) - start);
  } else item.textContent = "—";
  return item;
}
function updateClocks() {
  for (const item of document.querySelectorAll("[data-clock]")) {
    item.textContent = duration(
      (Number(item.dataset.end) || Date.now() / 1000) - Number(item.dataset.clock),
    );
  }
  for (const item of document.querySelectorAll("[data-synced]")) {
    const age = (Date.now() - lastRefresh) / 1000;
    item.textContent =
      age > 10
        ? `Connection interrupted; last status received ${duration(age)} ago.`
        : `Status received ${duration(age)} ago`;
    item.classList.toggle("connection-warning", age > 10);
  }
}
function renderRunActivity(card, run, jobs) {
  const live = ["running", "paused", "interrupted", "canceled"].includes(run.state);
  const current =
    jobs.find((job) => job.state === "running") || jobs.find((job) => job.state === "queued");
  const metadata = jobs.map((job) => JSON.parse(job.result));
  const starts = metadata.map((item) => item.queued_at || item.started_at).filter(Boolean);
  const ends = metadata.map((item) => item.finished_at).filter(Boolean);
  if (starts.length) {
    const elapsed = node("span", "Elapsed: ");
    const ended = jobs.every((job) =>
      ["completed", "failed", "stale", "canceled", "skipped"].includes(job.state),
    );
    elapsed.append(clock(Math.min(...starts), ended && ends.length ? Math.max(...ends) : null));
    card.append(elapsed);
  }
  if (!live || !current) return;
  const detail = JSON.parse(current.result);
  const row = data.rows.find((item) => item.id === current.row_id);
  const activity = node("section");
  activity.className = "run-activity";
  const title = node("strong", row?.fields.Reference || "Selected component");
  title.className = current.state === "running" ? "working" : "";
  activity.append(title);
  let message =
    detail.progress?.message || "Queued; waiting for earlier rows or another run to finish.";
  if (run.state === "paused")
    message = `Paused. ${current.state === "running" ? "An in-flight request may still finish." : "Resume to continue."}`;
  if (run.state === "interrupted") message = "Interrupted by app restart. Resume to continue.";
  if (run.state === "canceled")
    message = "Canceled. Finishing any in-flight work; results will not replace the row.";
  activity.append(node("p", message));
  if (detail.progress?.at && current.state === "running" && run.state === "running") {
    const waiting = node("small", "Time in this step: ");
    waiting.append(clock(detail.progress.at));
    activity.append(
      waiting,
      node(
        "small",
        "Supplier requests can wait up to 30s each; model requests up to 60s. A row can need several requests.",
      ),
    );
  }
  if (detail.activity?.length > 1) {
    const history = node("details");
    history.append(node("summary", "Recent steps"));
    history.open = activityExpanded;
    history.ontoggle = () => {
      activityExpanded = history.open;
    };
    const list = node("ol");
    for (const item of detail.activity.slice(-5))
      list.append(node("li", `${new Date(item.at * 1000).toLocaleTimeString()} ${item.message}`));
    history.append(list);
    activity.append(history);
  }
  const synced = node("small");
  synced.dataset.synced = "true";
  activity.append(synced);
  card.append(activity);
  updateClocks();
}

function renderRowActions(card, jobs) {
  const details = node("details");
  details.className = "run-row-actions";
  details.open = jobs.some((job) => job.state === "skipped");
  const planned = jobs.every((job) => JSON.parse(job.result).procedure);
  details.append(
    node(
      "summary",
      planned ? `All ${jobs.length} selected rows` : `${jobs.length} recorded rows (older run)`,
    ),
  );
  const names = {
    search: "Search",
    validate: "Validate existing selection",
    both: "Search then validate",
    skip: "Skipped",
  };
  const entries = jobs.map((job) => {
    const metadata = JSON.parse(job.result);
    const row = data.rows.find((item) => item.id === job.row_id);
    return [
      row?.fields.Reference || job.row_id,
      `${names[metadata.procedure] || "Procedure"}: ${job.state}. ${metadata.reason || job.error || ""}`,
    ];
  });
  details.append(propertyTable(entries));
  card.append(details);
}

function selectionCoverage(jobs) {
  if (!jobs.every((job) => JSON.parse(job.result).procedure)) {
    return "original selection/skip counts unavailable for this older run";
  }
  return `${jobs.filter((job) => job.state === "skipped").length} skipped (${jobs.length} selected)`;
}
function renderRuns() {
  const projectIds = new Set(
    data.rows.filter((row) => row.project === project).map((row) => row.id),
  );
  const jobs = data.jobs.filter((job) => projectIds.has(job.row_id));
  const ids = new Set(jobs.map((job) => job.run));
  const runs = data.runs.filter((run) => ids.has(run.id));
  const spend = data.spend[project] || 0;
  $("spend").textContent = `BOM inference spend: $${spend.toFixed(5)}`;
  const run =
    runs.find((item) => ["running", "paused", "interrupted"].includes(item.state)) || runs[0];
  if (!run) {
    $("runs").replaceChildren();
    runRenderKey = "";
    return;
  }
  const runJobs = data.jobs.filter((job) => job.run === run.id);
  const signature = JSON.stringify([project, run, runJobs]);
  if (signature === runRenderKey) return;
  runRenderKey = signature;
  $("runs").replaceChildren();
  const eligible = runJobs.filter((job) => job.state !== "skipped");
  const finished = eligible.filter((job) =>
    ["completed", "failed", "stale", "canceled"].includes(job.state),
  ).length;
  const failed = runJobs.filter((job) => job.state === "failed").length;
  const names = {
    search: `Searching ${supplierName()}`,
    validate: "Validating selections",
    both: "Searching and validating",
  };
  const icons = { running: "↻", completed: "✓", paused: "Ⅱ", canceled: "■", interrupted: "⚠" };
  const card = node("div");
  card.className = `run-card ${run.state}`;
  const title = node(
    "strong",
    `${icons[run.state] || "⚠"} ${run.state === "completed" ? "Completed" : run.state[0].toUpperCase() + run.state.slice(1)}: ${names[run.procedure]}`,
  );
  card.append(
    title,
    node(
      "span",
      `${finished} of ${eligible.length} rows processed; ${selectionCoverage(runJobs)}${failed ? `; ${failed} failed` : ""}`,
    ),
  );
  const progress = node("progress");
  progress.max = Math.max(1, eligible.length);
  progress.value = finished;
  card.append(progress);
  card.append(
    node(
      "small",
      `$${run.spent.toFixed(5)} spent${run.reserved ? `; up to $${run.reserved.toFixed(5)} pending charges` : ""}`,
    ),
  );
  renderRunActivity(card, run, runJobs);
  renderRowActions(card, runJobs);
  const allowed = {
    pause: run.state === "running",
    resume: ["paused", "interrupted"].includes(run.state),
    cancel: ["running", "paused", "interrupted"].includes(run.state),
  };
  for (const [action, label] of [
    ["pause", "Ⅱ Pause"],
    ["resume", "▶ Resume"],
    ["cancel", "■ Cancel"],
  ]) {
    const control = button(label, async () => {
      await api(`/api/runs/${run.id}/${action}`, json({}));
      await refresh();
    });
    control.disabled = !allowed[action];
    card.append(control);
  }
  for (const job of runJobs.filter((item) => item.error)) card.append(node("small", job.error));
  $("runs").append(card);
  updateClocks();
}
function detail() {
  const row = data.rows.find((item) => item.id === active);
  if (!row) {
    $("detail").replaceChildren(
      node("p", "Select a component to inspect its evidence and review it."),
    );
    return;
  }
  const revision = `${row.id}:${row.revision}`;
  if (detailRevision === revision) return;
  detailRevision = revision;
  const panel = $("detail");
  const title = node("h2", row.fields.Reference);
  title.append(badge(row.compatibility));
  const close = button("×", () => {
    active = "";
    detailRevision = "";
    render();
    document.querySelector(".reference button")?.focus();
  });
  close.className = "close-details";
  close.setAttribute("aria-label", "Close row details");
  close.title = "Close row details";
  panel.replaceChildren(close, title);
  const comparison = node("div");
  comparison.className = "comparison";
  const kicad = node("section");
  kicad.append(
    node("h3", "KiCad properties"),
    propertyTable(Object.entries(row.bom || row.fields)),
  );
  const supplier = node("section");
  supplier.id = "supplier";
  supplier.dataset.key = productKey(row);
  comparison.append(kicad, supplier);
  panel.append(comparison);
  renderChecklist(row, panel);
  renderProduct(row);
  void loadProduct(row);
  const editPanel = node("section");
  editPanel.className = "edit-panel";
  editPanel.append(node("h3", "Edit requirements & review"));
  const edits = {};
  for (const field of ["Final Item Count", "Value", "Footprint", "Comment"]) {
    const label = node("label", field);
    const input = node("input");
    input.value = row.fields[field] || "";
    input.oninput = () => {
      edits[field] = input.value;
    };
    label.append(input);
    editPanel.append(label);
  }
  const patch = async (changes) => {
    await api(`/api/rows/${row.id}`, json({ revision: row.revision, ...changes }, "PATCH"));
    await refresh();
  };
  editPanel.append(
    button("Save edits", () => patch({ fields: edits })),
    button("Approve", () => patch({ review: "approved" })),
    button("Not needed", () => patch({ review: "not needed" })),
    button("Allow automated replacement", () => patch({ review: "", unlock: true })),
    node(
      "small",
      "Allow automated replacement keeps this part selected and lets a future search replace it.",
    ),
  );
  const label = node(
    "label",
    row.supplier === "jlcpcb" ? "Replacement JLCPCB C-number" : "Replacement TME symbol",
  );
  const symbol = node("input");
  symbol.value = row.selection;
  label.append(symbol);
  editPanel.append(label);
  editPanel.append(
    button("Save replacement", async () => {
      await api(
        `/api/rows/${row.id}/substitute`,
        json({ symbol: symbol.value, revision: row.revision }),
      );
      await refresh();
    }),
  );
  panel.append(editPanel);
  renderMapping(row, panel);
}
function renderMapping(row, panel) {
  const proposal = row.evidence.proposed_mapping;
  if (proposal && Object.values(proposal).some((items) => items.length)) {
    panel.append(
      node("h3", "Proposed footprint constraints"),
      propertyTable(
        Object.entries(proposal).map(([name, items]) => [
          name,
          items.map((item) => item.join(" / ")).join("; "),
        ]),
      ),
    );
    panel.append(
      node(
        "p",
        "Accept these only after comparing them with the KiCad footprint. Acceptance saves this " +
          "row's mapping; it does not approve the component or update global mappings. " +
          "Prior validation and human review are cleared. " +
          "Run validation afterwards, then review the part again.",
      ),
    );
    const accepted = Boolean(row.evidence.mapping_approved);
    const accept = button(
      accepted
        ? "Footprint constraints accepted for this row"
        : "Accept footprint constraints for this row",
      async () => {
        await api(`/api/rows/${row.id}/mapping`, json({ revision: row.revision }));
        await refresh();
      },
    );
    accept.disabled = accepted;
    panel.append(accept);
  }
}

let pendingImport;
$("upload").onsubmit = safe(async (event) => {
  event.preventDefault();
  const expected = supplier;
  pendingImport = new FormData(event.target);
  const result = await api("/api/import?preview=1", { method: "POST", body: pendingImport });
  if (expected !== supplier) return;
  $("import-summary").textContent =
    `${result.rows.length} rows. Original columns and existing review statuses will be preserved. CSV imports do not contain the original API evidence; use database backups for full restoration.`;
  $("import-preview").textContent = result.rows
    .slice(0, 8)
    .map(
      (row) =>
        `${row.fields.Reference}: ${row.fields.Value} / ${row.fields.Footprint} / ${row.verdict || "not searched"}`,
    )
    .join("\n");
  $("import-dialog").showModal();
});
$("confirm-import").onclick = safe(async () => {
  const result = await api("/api/import", { method: "POST", body: pendingImport });
  project = result.project;
  selected.clear();
  $("import-dialog").close();
  await refresh();
});
$("cancel-import").onclick = () => $("import-dialog").close();
$("supplier-choice").onchange = safe(async () => {
  supplier = $("supplier-choice").value;
  selected.clear();
  active = "";
  anchor = "";
  detailRevision = "";
  runRenderKey = "";
  pendingRun = null;
  $("run-dialog").close();
  $("import-dialog").close();
  $("supplier-policy").textContent =
    supplier === "jlcpcb"
      ? "In-stock Economic PCBA only. Basic and preferred Extended first; ordinary Extended adds $3.07 per distinct part. Prices in USD."
      : "In-stock components only. Selections and reviews are saved separately.";
  data = { rows: [], runs: [], jobs: [], events: [], spend: {} };
  render();
  await refresh();
});
$("project").onchange = () => {
  project = $("project").value;
  selected.clear();
  active = "";
  render();
};
$("basket").onclick = safe(async () => {
  const bom = $("project").value;
  const target = $("supplier-choice").value;
  if (!bom) return;
  const control = $("basket");
  control.disabled = true;
  control.setAttribute("aria-busy", "true");
  const url = `/api/export/${encodeURIComponent(bom)}.csv?basket=1&supplier=${target}`;
  try {
    let response = await fetch(url);
    if (response.status === 409) {
      const { error } = await response.json();
      if (!window.confirm(error)) return;
      response = await fetch(`${url}&allow_unreviewed=1`);
    }
    if (!response.ok) throw new Error((await response.json()).error || "Basket export failed.");
    const objectUrl = URL.createObjectURL(await response.blob());
    const link = node("a");
    link.href = objectUrl;
    link.download = `${target}-basket.csv`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
  } finally {
    control.removeAttribute("aria-busy");
    control.disabled = !$("project").value;
  }
});
$("filter").oninput = render;
for (const header of document.querySelectorAll("[data-sort]")) {
  header.onclick = () => {
    descending = header.dataset.sort === sortColumn ? !descending : false;
    sortColumn = header.dataset.sort;
    render();
  };
}
$("all").onclick = () => {
  for (const row of visible()) selected.add(row.id);
  render();
};
$("none").onclick = () => {
  selected.clear();
  render();
};
let pendingRun;
$("preview").onclick = safe(async () => {
  const expected = supplier;
  const proposedRun = { rows: [...selected], procedure: $("procedure").value };
  const plan = await api("/api/runs/preview", json(proposedRun));
  if (expected !== supplier) return;
  pendingRun = proposedRun;
  const eligible = plan.rows.filter((row) => row.procedure !== "skip");
  $("allowance").value = (eligible.length * 0.008).toFixed(3);
  $("run-summary").textContent =
    `${plan.rows.length} selected: ${eligible.length} will run, ${plan.rows.length - eligible.length} skipped. Model: Gemini 2.5 Flash Lite. Maximum $0.008 inference per processed row.`;
  const names = {
    search: `Search ${supplierName()}`,
    validate: "Validate existing selection",
    both: "Search then validate",
    skip: "Skip",
  };
  $("run-plan").replaceChildren(
    propertyTable(
      plan.rows.map((row) => [row.reference, `${names[row.procedure]}. ${row.reason}`]),
    ),
  );
  $("run").disabled = !eligible.length;
  $("run").textContent = `Run procedures (${eligible.length} rows)`;
  $("run-dialog").showModal();
});
$("close").onclick = () => $("run-dialog").close();
$("run").onclick = safe(async () => {
  await api(
    "/api/runs",
    json({
      ...pendingRun,
      allowance: Number($("allowance").value),
    }),
  );
  $("run-dialog").close();
  await refresh();
});
setInterval(safe(refresh), 2000);
setInterval(updateClocks, 1000);
safe(refresh)();
