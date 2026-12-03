/* Equipment Lending — static SPA.
 * Hash routes call the public REST API through nginx. There is no server-side
 * rendering and no business rule in the browser: the services are the source
 * of truth.
 */
import { api } from "./api.js";
import { hydrateIcons, icon } from "./icons.js";
import {
  animateCounters,
  attachSpotlight,
  confirmAction,
  esc,
  formatDate,
  guardDateRanges,
  initials,
  setBusy,
  toast,
} from "./ui.js";

const app = document.getElementById("app");
let renderToken = 0;

/* ---------------------------------------------------------------- theme */
const root = document.documentElement;
const themeToggle = document.getElementById("theme-toggle");

function themeTarget() {
  return root.dataset.theme === "light" ? "dark" : "light";
}

function syncThemeToggle() {
  if (!themeToggle) return;
  const next = themeTarget();
  themeToggle.setAttribute("aria-label", `Switch to ${next} theme`);
  themeToggle.setAttribute("title", `Switch to ${next} theme`);
  themeToggle.setAttribute("aria-pressed", root.dataset.theme === "light" ? "true" : "false");
}

if (themeToggle) {
  syncThemeToggle();
  themeToggle.addEventListener("click", () => {
    const next = themeTarget();
    root.dataset.theme = next;
    try {
      localStorage.setItem("lending-theme", next);
    } catch (error) {
      /* private mode: theme still changes for this page */
    }
    syncThemeToggle();
  });
}

/* -------------------------------------------------------- service pulse */
const statusPill = document.getElementById("service-status");
async function checkHealth() {
  if (!statusPill) return;
  const text = statusPill.querySelector("[data-status-text]");
  statusPill.classList.add("is-checking");
  statusPill.classList.remove("is-offline");
  if (text) text.textContent = "Checking…";
  try {
    await api.health();
    statusPill.classList.remove("is-checking", "is-offline");
    if (text) text.textContent = "Gateway online";
  } catch (error) {
    statusPill.classList.remove("is-checking");
    statusPill.classList.add("is-offline");
    if (text) text.textContent = "Gateway offline";
  }
}

/* --------------------------------------------------------------- router */
function parseHash() {
  const raw = (window.location.hash || "#/equipment").replace(/^#/, "");
  const [pathPart, queryPart = ""] = raw.split("?");
  const segments = pathPart.split("/").filter(Boolean);
  const params = new URLSearchParams(queryPart);

  let name = "not-found";
  let section = segments[0] || "equipment";
  if (segments.length === 0 || (segments.length === 1 && segments[0] === "equipment")) {
    name = "equipment";
    section = "equipment";
  } else if (segments.length === 3 && segments[0] === "equipment" && segments[2] === "edit") {
    name = "equipment-edit";
    section = "equipment";
  } else if (segments.length === 1 && segments[0] === "loans") {
    name = "loans";
    section = "loans";
  } else if (segments.length === 3 && segments[0] === "loans" && segments[2] === "edit") {
    name = "loan-edit";
    section = "loans";
  }
  return { name, segments, params, section };
}

function setActiveNav(section) {
  document.querySelectorAll("[data-nav]").forEach((link) => {
    const active = link.dataset.nav === section;
    link.classList.toggle("is-active", active);
    if (active) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
}

function skeletonView() {
  return `
    <div class="loading-state" aria-hidden="true">
      <div class="skeleton skeleton--head"></div>
      <div class="skeleton-row">
        <div class="skeleton skeleton--panel"></div>
        <div class="skeleton skeleton--panel"></div>
      </div>
      <div class="skeleton skeleton--grid"></div>
    </div>`;
}

async function renderRoute() {
  const token = ++renderToken;
  const route = parseHash();
  setActiveNav(route.section);
  app.innerHTML = skeletonView();
  app.setAttribute("aria-busy", "true");

  try {
    const view = await resolveView(route);
    if (token !== renderToken) return;
    app.innerHTML = view.html;
    document.title = view.title;
    hydrateIcons(app);
    animateCounters(app);
    attachSpotlight(app);
    guardDateRanges(app);
    if (view.mount) view.mount(app, route);
    app.removeAttribute("aria-busy");
    window.scrollTo(0, 0);
  } catch (error) {
    if (token !== renderToken) return;
    const view = errorView(error);
    app.innerHTML = view.html;
    document.title = "Problem · Equipment Lending";
    hydrateIcons(app);
    if (view.mount) view.mount(app, route);
    app.removeAttribute("aria-busy");
  }
}

function resolveView(route) {
  if (route.name === "equipment") return equipmentView(route);
  if (route.name === "equipment-edit") return equipmentEditView(route);
  if (route.name === "loans") return loansView(route);
  if (route.name === "loan-edit") return loanEditView(route);
  return notFoundView();
}

/* ------------------------------------------------------------- shared UI */
function pageHead({ eyebrow, iconName, title, lede, stats }) {
  return `
    <section class="page-head" aria-labelledby="page-title">
      <div class="page-head__copy">
        <p class="eyebrow">${icon(iconName, 13)} ${esc(eyebrow)}</p>
        <h1 id="page-title"><span class="gradient-text">${esc(title)}</span></h1>
        <p class="lede">${esc(lede)}</p>
      </div>
      <div class="stat-row" aria-label="Overview">${stats}</div>
    </section>`;
}

function stat(value, label, modifier = "") {
  return `
    <div class="stat ${modifier}">
      <span class="stat-value" data-count="${Number(value) || 0}">${Number(value) || 0}</span>
      <span class="stat-label">${esc(label)}</span>
    </div>`;
}

function backLink(href, label) {
  return `<a class="back-link" href="${href}">${icon("arrow-left", 15)} ${esc(label)}</a>`;
}

/* ------------------------------------------------------------ equipment */
async function equipmentView(route) {
  const availableFrom = route.params.get("available_from") || "";
  const availableTo = route.params.get("available_to") || "";
  const searching = Boolean(availableFrom || availableTo);

  const all = await api.equipment.list();
  let items = all.items;
  let searchError = null;

  if (searching) {
    try {
      const filtered = await api.equipment.list({
        available_from: availableFrom,
        available_to: availableTo,
      });
      items = filtered.items;
    } catch (error) {
      if (error.status === 400) {
        searchError = error;
        toast(error.message, "error");
      } else {
        throw error;
      }
    }
  }

  const filteredView = searching && !searchError;
  const equipmentList = items.length
    ? `<div class="card-grid">${items.map(equipmentCard).join("")}</div>`
    : emptyState({
        iconName: filteredView ? "search" : "box",
        title: filteredView
          ? "No equipment available in that date range"
          : "No equipment registered",
        text: filteredView
          ? "Every registered item is booked inside these dates. Try widening the range or browse the full inventory."
          : "The inventory is waiting for its first item. Use the form above to add something worth lending.",
        action: filteredView
          ? `<a class="btn btn-ghost" href="#/equipment">${icon("arrow-left", 15)} Browse all equipment</a>`
          : `<a class="btn btn-primary" href="#equipment-add-form">${icon("plus", 16)} Add your first item</a>`,
      });

  const html = `
    <div class="route-view">
      ${pageHead({
        eyebrow: "Inventory control",
        iconName: "sparkles",
        title: "Equipment",
        lede: "Register gear, scan availability for a date range, and keep every lending-ready item in one tidy place.",
        stats:
          stat(filteredView ? items.length : all.items.length, filteredView ? "Free to borrow" : "Items in inventory") +
          `<div class="stat"><span class="stat-value stat-value--text"><span class="live-dot" aria-hidden="true"></span>${filteredView ? "Filtered" : "Live"}</span><span class="stat-label">Availability check</span></div>`,
      })}

      <div class="workbench">
        <section class="panel" aria-labelledby="add-title">
          <div class="panel-head">
            <span class="icon-chip" aria-hidden="true">${icon("plus", 20)}</span>
            <div>
              <h2 id="add-title">Add equipment</h2>
              <p class="panel-sub">Give a new item a name and a short description so it is easy to recognise later.</p>
            </div>
          </div>
          <form class="inline-form" id="equipment-add-form">
            <label class="field">
              <span class="field-label">Name</span>
              <input name="name" required maxlength="100" placeholder="e.g. Sony A7 IV" autocomplete="off">
            </label>
            <label class="field field--grow">
              <span class="field-label">Description</span>
              <input name="description" maxlength="500" placeholder="Short note — condition, accessories, location…" autocomplete="off">
            </label>
            <div class="inline-actions">
              <button class="btn btn-primary" type="submit">${icon("plus", 17)} Add equipment</button>
            </div>
          </form>
        </section>

        <section class="panel" aria-labelledby="find-title">
          <div class="panel-head">
            <span class="icon-chip icon-chip--cyan" aria-hidden="true">${icon("calendar", 20)}</span>
            <div>
              <h2 id="find-title">Availability radar</h2>
              <p class="panel-sub">Find gear that is completely free during an inclusive date range.</p>
            </div>
          </div>
          <form class="inline-form" id="availability-form">
            <label class="field">
              <span class="field-label">From</span>
              <input type="date" name="available_from" value="${esc(availableFrom)}">
            </label>
            <label class="field">
              <span class="field-label">To</span>
              <input type="date" name="available_to" value="${esc(availableTo)}">
            </label>
            <div class="inline-actions">
              <button class="btn btn-primary" type="submit">${icon("search", 17)} Search</button>
              ${searching ? `<a class="btn btn-ghost" href="#/equipment">${icon("x", 16)} Clear</a>` : ""}
            </div>
          </form>
        </section>
      </div>

      <section class="collection" aria-labelledby="inventory-title">
        <div class="section-head">
          <div>
            <h2 id="inventory-title">
              ${filteredView ? `Available ${esc(formatDate(availableFrom))}${availableFrom && availableTo ? " → " : ""}${esc(formatDate(availableTo))}` : "All equipment"}
              <span class="count-pill">${items.length}</span>
            </h2>
            <p class="panel-sub">${filteredView ? "Items with no active loan overlapping this range." : "Everything currently registered in the workspace."}</p>
          </div>
          ${filteredView ? `<a class="btn btn-ghost btn-sm" href="#/equipment">${icon("arrow-left", 15)} View all</a>` : ""}
        </div>

        ${searchError ? `<div class="form-alert" role="alert">${icon("alert", 15)} ${esc(searchError.message)} Showing all equipment.</div>` : ""}
        ${equipmentList}
      </section>
    </div>`;

  return {
    title: "Equipment · Equipment Lending",
    html,
    mount() {
      const addForm = app.querySelector("#equipment-add-form");
      if (addForm) {
        addForm.addEventListener("submit", async (event) => {
          event.preventDefault();
          const button = addForm.querySelector('button[type="submit"]');
          const values = Object.fromEntries(new FormData(addForm));
          setBusy(button, true);
          try {
            const item = await api.equipment.create(values);
            toast(`Added equipment #${item.id}: ${item.name}.`);
            await renderRoute();
          } catch (error) {
            toast(error.message, "error");
            setBusy(button, false);
          }
        });
      }

      const availabilityForm = app.querySelector("#availability-form");
      if (availabilityForm) {
        availabilityForm.addEventListener("submit", (event) => {
          event.preventDefault();
          const values = new FormData(availabilityForm);
          const params = new URLSearchParams();
          const from = values.get("available_from");
          const to = values.get("available_to");
          if (from) params.set("available_from", from);
          if (to) params.set("available_to", to);
          const next = `#/equipment${params.toString() ? `?${params}` : ""}`;
          if (window.location.hash === next) renderRoute();
          else window.location.hash = next;
        });
      }

      app.querySelectorAll("[data-delete]").forEach((button) => {
        button.addEventListener("click", async () => {
          const id = button.dataset.delete;
          const name = button.dataset.name;
          const confirmed = await confirmAction({
            title: "Remove equipment?",
            text: `Remove “${name}” from the inventory? Its cancelled loan history is deleted too.`,
            confirmLabel: "Remove",
          });
          if (!confirmed) return;
          setBusy(button, true);
          try {
            await api.equipment.remove(id);
            toast(`Removed equipment #${id}.`);
            await renderRoute();
          } catch (error) {
            toast(error.message, "error");
            setBusy(button, false);
          }
        });
      });
    },
  };
}

function equipmentCard(item, index) {
  return `
    <article class="equip-card" style="--i: ${index}" data-glow aria-labelledby="equip-title-${item.id}">
      <div class="equip-top">
        <span class="equip-icon" aria-hidden="true">${icon("box", 22)}</span>
        <span class="id-chip">#${item.id}</span>
      </div>
      <div class="equip-body">
        <h3 class="equip-name" id="equip-title-${item.id}">${esc(item.name)}</h3>
        ${item.description ? `<p class="equip-desc">${esc(item.description)}</p>` : `<p class="equip-desc is-empty">No description yet.</p>`}
      </div>
      <div class="equip-actions">
        <a class="btn btn-soft btn-sm" href="#/loans?equipment_id=${item.id}">
          ${icon("list", 15)} Loans ${icon("arrow-right", 13)}
        </a>
        <span class="spacer"></span>
        <a class="icon-btn" href="#/equipment/${item.id}/edit" aria-label="Edit ${esc(item.name)}" title="Edit equipment">${icon("pencil", 16)}</a>
        <button class="icon-btn icon-btn--danger" type="button" data-delete="${item.id}" data-name="${esc(item.name)}" aria-label="Remove ${esc(item.name)}" title="Remove equipment">${icon("trash", 16)}</button>
      </div>
    </article>`;
}

async function equipmentEditView(route) {
  const id = route.segments[1];
  const item = await api.equipment.get(id);

  const html = `
    <div class="route-view edit-shell">
      ${backLink("#/equipment", "Back to equipment")}
      ${pageHead({
        eyebrow: `Equipment #${item.id}`,
        iconName: "pencil",
        title: "Edit equipment",
        lede: "Keep the name and description accurate — it is the first thing people see when choosing gear.",
        stats: `<div class="stat"><span class="stat-value stat-value--text">#${item.id}</span><span class="stat-label">Record</span></div>`,
      })}

      <section class="panel form-panel" aria-labelledby="form-title">
        <div class="panel-head">
          <span class="icon-chip" aria-hidden="true">${icon("box", 20)}</span>
          <div>
            <h2 id="form-title">Item details</h2>
            <p class="panel-sub">Changes apply immediately across the SPA and the REST API.</p>
          </div>
        </div>

        <form class="form-stack" id="equipment-edit-form">
          <label class="field">
            <span class="field-label">Name</span>
            <input name="name" required maxlength="100" autocomplete="off" value="${esc(item.name)}">
            <span class="field-hint">Required · up to 100 characters.</span>
          </label>
          <label class="field">
            <span class="field-label">Description</span>
            <input name="description" maxlength="500" autocomplete="off" value="${esc(item.description || "")}">
            <span class="field-hint">Optional · up to 500 characters. Mention condition, accessories, or storage.</span>
          </label>
          <div class="form-actions">
            <button class="btn btn-primary" type="submit">${icon("check", 17)} Save changes</button>
            <a class="btn btn-ghost" href="#/equipment">${icon("x", 16)} Cancel</a>
            <span class="spacer"></span>
            <a class="btn btn-ghost" href="#/loans?equipment_id=${item.id}">${icon("list", 16)} View loans</a>
          </div>
        </form>
      </section>
    </div>`;

  return {
    title: "Edit equipment · Equipment Lending",
    html,
    mount() {
      const form = app.querySelector("#equipment-edit-form");
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const button = form.querySelector('button[type="submit"]');
        const values = Object.fromEntries(new FormData(form));
        setBusy(button, true);
        try {
          await api.equipment.update(id, {
            name: values.name,
            description: values.description || null,
          });
          toast(`Updated equipment #${id}.`);
          window.location.hash = "#/equipment";
        } catch (error) {
          toast(error.message, "error");
          setBusy(button, false);
        }
      });
    },
  };
}

/* ---------------------------------------------------------------- loans */
async function loadLoans(equipmentId, status) {
  try {
    const payload = await api.loans.list({ equipment_id: equipmentId, status });
    return { items: payload.items, error: null };
  } catch (error) {
    if (error.status !== 400) throw error;
    toast(error.message, "error");
    const fallback = await api.loans.list();
    return { items: fallback.items, error };
  }
}

async function loansView(route) {
  const equipmentId = route.params.get("equipment_id") || "";
  const status = route.params.get("status") || "";

  const [equipmentPayload, loanResult] = await Promise.all([
    api.equipment.list(),
    loadLoans(equipmentId, status),
  ]);
  const equipment = equipmentPayload.items;
  const loans = loanResult.items;
  const filterError = loanResult.error;
  const names = new Map(equipment.map((item) => [item.id, item.name]));
  const active = loans.filter((loan) => loan.status === "active").length;
  const cancelled = loans.length - active;
  const hasFilters = Boolean(!filterError && (equipmentId || status));

  const options = equipment
    .map(
      (item) =>
        `<option value="${item.id}"${String(item.id) === equipmentId ? " selected" : ""}>#${item.id} · ${esc(item.name)}</option>`
    )
    .join("");

  const createPanel = equipment.length
    ? `<section class="panel section-spaced" aria-labelledby="create-loan-title">
        <div class="panel-head">
          <span class="icon-chip" aria-hidden="true">${icon("plus", 20)}</span>
          <div>
            <h2 id="create-loan-title">Create a loan</h2>
            <p class="panel-sub">Pick an item and an inclusive date range. Overlapping active loans are rejected automatically.</p>
          </div>
        </div>
        <form class="inline-form" id="loan-create-form">
          <label class="field field--grow">
            <span class="field-label">Equipment</span>
            <select name="equipment_id" required>
              <option value="">Choose an item…</option>
              ${options}
            </select>
          </label>
          <label class="field">
            <span class="field-label">From</span>
            <input type="date" name="from_date" required>
          </label>
          <label class="field">
            <span class="field-label">To</span>
            <input type="date" name="to_date" required>
          </label>
          <button class="btn btn-primary" type="submit">${icon("calendar", 17)} Create loan</button>
        </form>
        <p class="form-note">${icon("shield", 14)} Double-booking is blocked by a PostgreSQL exclusion constraint — even racing requests cannot both win.</p>
      </section>`
    : `<section class="panel section-spaced">
        <div class="notice">
          <span class="icon-chip icon-chip--pink" aria-hidden="true">${icon("box", 20)}</span>
          <div>
            <h3>No equipment yet</h3>
            <p>Add some <a href="#/equipment">equipment</a> first.</p>
          </div>
        </div>
      </section>`;

  const ledger = loans.length
    ? `<div class="loan-list">${loans.map((loan, index) => loanRow(loan, index, names)).join("")}</div>`
    : emptyState({
        iconName: "clock",
        title: "No loans found",
        text: hasFilters
          ? "No loans match these filters. Try another item or status."
          : "The ledger is empty. Create a loan above and it will appear here instantly.",
        action: hasFilters
          ? `<a class="btn btn-ghost" href="#/loans">${icon("x", 15)} Clear filters</a>`
          : "",
      });

  const html = `
    <div class="route-view">
      ${pageHead({
        eyebrow: "Lending desk",
        iconName: "activity",
        title: "Loans",
        lede: "Create a hand-off, reschedule active loans, and keep a clear record of every item on the move.",
        stats:
          stat(loans.length, "Loans shown") +
          stat(active, "Active", "stat--ok") +
          stat(cancelled, "Cancelled", "stat--muted"),
      })}

      ${createPanel}

      <section class="panel ledger-panel" aria-labelledby="ledger-title">
        <div class="section-head">
          <div>
            <h2 id="ledger-title">Loan ledger <span class="count-pill">${loans.length}</span></h2>
            <p class="panel-sub">${hasFilters ? "Filtered view of all recorded loans." : "Every recorded loan in creation order, including cancelled history."}</p>
          </div>
          ${hasFilters ? `<a class="btn btn-ghost btn-sm" href="#/loans">${icon("x", 15)} Reset filters</a>` : ""}
        </div>

        <form class="toolbar" id="loan-filters" aria-label="Filter loans">
          <label class="field">
            <span class="field-label">Equipment</span>
            <select name="equipment_id">
              <option value="">Any item</option>
              ${options}
            </select>
          </label>
          <label class="field">
            <span class="field-label">Status</span>
            <select name="status">
              <option value="">Any status</option>
              <option value="active"${status === "active" ? " selected" : ""}>Active</option>
              <option value="cancelled"${status === "cancelled" ? " selected" : ""}>Cancelled</option>
            </select>
          </label>
          <button class="btn btn-ghost" type="submit">${icon("filter", 15)} Apply filters</button>
          <span class="toolbar-spacer"></span>
          <span class="muted tiny">${loans.length} result${loans.length === 1 ? "" : "s"}</span>
        </form>

        ${filterError ? `<div class="form-alert" role="alert">${icon("alert", 15)} ${esc(filterError.message)} Filters were ignored.</div>` : ""}
        ${ledger}
      </section>
    </div>`;

  return {
    title: "Loans · Equipment Lending",
    html,
    mount() {
      const createForm = app.querySelector("#loan-create-form");
      if (createForm) {
        createForm.addEventListener("submit", async (event) => {
          event.preventDefault();
          const button = createForm.querySelector('button[type="submit"]');
          const values = new FormData(createForm);
          if (!values.get("equipment_id")) {
            toast("Please choose equipment.", "error");
            return;
          }
          setBusy(button, true);
          try {
            const loan = await api.loans.create({
              equipment_id: Number(values.get("equipment_id")),
              from_date: values.get("from_date"),
              to_date: values.get("to_date"),
            });
            toast(`Created loan #${loan.id}.`);
            await renderRoute();
          } catch (error) {
            toast(error.message, "error");
            setBusy(button, false);
          }
        });
      }

      const filters = app.querySelector("#loan-filters");
      if (filters) {
        filters.addEventListener("submit", (event) => {
          event.preventDefault();
          const values = new FormData(filters);
          const params = new URLSearchParams();
          ["equipment_id", "status"].forEach((key) => {
            const value = values.get(key);
            if (value) params.set(key, value);
          });
          const next = `#/loans${params.toString() ? `?${params}` : ""}`;
          if (window.location.hash === next) renderRoute();
          else window.location.hash = next;
        });
      }

      app.querySelectorAll("[data-cancel-loan]").forEach((button) => {
        button.addEventListener("click", async () => {
          const id = button.dataset.cancelLoan;
          const name = button.dataset.name;
          const confirmed = await confirmAction({
            title: "Cancel this loan?",
            text: `Cancel loan #${id} for “${name}”? The dates become available again and the record is kept as cancelled.`,
            confirmLabel: "Cancel loan",
          });
          if (!confirmed) return;
          setBusy(button, true);
          try {
            await api.loans.cancel(id);
            toast(`Cancelled loan #${id}.`);
            await renderRoute();
          } catch (error) {
            toast(error.message, "error");
            setBusy(button, false);
          }
        });
      });
    },
  };
}

function loanRow(loan, index, names) {
  const name = names.get(loan.equipment_id) || `Equipment #${loan.equipment_id}`;
  return `
    <article class="loan-row ${loan.status !== "active" ? "is-cancelled" : ""}" style="--i: ${index}" aria-label="Loan #${loan.id}">
      <div class="loan-eq">
        <span class="loan-avatar" aria-hidden="true">${esc(initials(name))}</span>
        <span class="loan-eq-text">
          <strong>${esc(name)}</strong>
          <small>Equipment #${loan.equipment_id}</small>
        </span>
      </div>
      <div class="loan-dates">
        <span class="date-cell">
          <span class="date-label">From</span>
          <time datetime="${esc(loan.from_date)}">${esc(formatDate(loan.from_date))}</time>
        </span>
        <span class="date-arrow" aria-hidden="true">${icon("arrow-right", 14)}</span>
        <span class="date-cell">
          <span class="date-label">To</span>
          <time datetime="${esc(loan.to_date)}">${esc(formatDate(loan.to_date))}</time>
        </span>
      </div>
      <div class="loan-status">
        <span class="tag ${esc(loan.status)}"><span class="status-dot" aria-hidden="true"></span>${esc(loan.status)}</span>
        <span class="loan-id">Loan #${loan.id}</span>
      </div>
      <div class="loan-actions">
        ${
          loan.status === "active"
            ? `<a class="icon-btn" href="#/loans/${loan.id}/edit" aria-label="Change loan #${loan.id} dates" title="Change dates">${icon("pencil", 16)}</a>
               <button class="icon-btn icon-btn--danger" type="button" data-cancel-loan="${loan.id}" data-name="${esc(name)}" aria-label="Cancel loan #${loan.id}" title="Cancel loan">${icon("ban", 16)}</button>`
            : `<span class="archived-note">Archived</span>`
        }
      </div>
    </article>`;
}

async function loanEditView(route) {
  const id = route.segments[1];
  const loan = await api.loans.get(id);
  let item = null;
  try {
    item = await api.equipment.get(loan.equipment_id);
  } catch (error) {
    if (error.status !== 404) throw error;
  }
  const name = item ? item.name : `Equipment #${loan.equipment_id}`;
  const active = loan.status === "active";

  const body = active
    ? `<form class="form-stack" id="loan-edit-form">
        <div class="form-grid-2">
          <label class="field">
            <span class="field-label">From</span>
            <input type="date" name="from_date" required value="${esc(loan.from_date)}">
          </label>
          <label class="field">
            <span class="field-label">To</span>
            <input type="date" name="to_date" required value="${esc(loan.to_date)}">
          </label>
        </div>
        <div class="form-actions">
          <button class="btn btn-primary" type="submit">${icon("check", 17)} Save new dates</button>
          <a class="btn btn-ghost" href="#/loans">${icon("x", 16)} Back</a>
        </div>
      </form>`
    : `<div class="notice">
        <span class="icon-chip icon-chip--pink" aria-hidden="true">${icon("ban", 20)}</span>
        <div>
          <h3>This loan is read-only</h3>
          <p>This loan is ${esc(loan.status)} and can no longer be changed.</p>
          <a class="btn btn-ghost btn-sm" href="#/loans">${icon("arrow-left", 15)} Back to loans</a>
        </div>
      </div>`;

  const html = `
    <div class="route-view edit-shell">
      ${backLink("#/loans", "Back to loans")}
      ${pageHead({
        eyebrow: `Loan #${loan.id}`,
        iconName: "calendar",
        title: "Change loan",
        lede: "Reschedule this hand-off. The new range is checked against every other active loan.",
        stats: `<div class="stat"><span class="stat-value stat-value--text">${esc(loan.status)}</span><span class="stat-label">Status</span></div>`,
      })}

      <div class="loan-summary">
        <div class="eq">
          <span class="loan-avatar" aria-hidden="true">${esc(initials(name))}</span>
          <span class="eq-text">
            <strong>${esc(name)}</strong>
            <small>Equipment #${loan.equipment_id} · Loan #${loan.id}</small>
          </span>
        </div>
        <div class="summary-meta">
          <span class="summary-dates">
            <span class="date-label">Current</span>
            <time datetime="${esc(loan.from_date)}">${esc(formatDate(loan.from_date))}</time>
            ${icon("arrow-right", 13)}
            <time datetime="${esc(loan.to_date)}">${esc(formatDate(loan.to_date))}</time>
          </span>
          <span class="tag ${esc(loan.status)}"><span class="status-dot" aria-hidden="true"></span>${esc(loan.status)}</span>
        </div>
      </div>

      <section class="panel form-panel" aria-labelledby="form-title">
        <div class="panel-head">
          <span class="icon-chip icon-chip--cyan" aria-hidden="true">${icon("calendar", 20)}</span>
          <div>
            <h2 id="form-title">New date range</h2>
            <p class="panel-sub">Both dates are inclusive. An overlap with another active loan will be rejected.</p>
          </div>
        </div>
        ${body}
      </section>
    </div>`;

  return {
    title: "Change loan · Equipment Lending",
    html,
    mount() {
      const form = app.querySelector("#loan-edit-form");
      if (!form) return;
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const button = form.querySelector('button[type="submit"]');
        const values = Object.fromEntries(new FormData(form));
        setBusy(button, true);
        try {
          await api.loans.update(id, values);
          toast(`Updated loan #${id}.`);
          window.location.hash = "#/loans";
        } catch (error) {
          toast(error.message, "error");
          setBusy(button, false);
        }
      });
    },
  };
}

/* ---------------------------------------------------------- empty/error */
function emptyState({ iconName, title, text, action = "" }) {
  return `
    <div class="empty">
      <span class="empty-icon" aria-hidden="true">${icon(iconName, 30)}</span>
      <div>
        <h3>${esc(title)}</h3>
        <p>${esc(text)}</p>
      </div>
      ${action}
    </div>`;
}

function errorView(error) {
  const status = Number(error && error.status);
  let heading = "Something went wrong";
  if (status === 0) heading = "Gateway unreachable";
  else if (status === 404) heading = "Not found";
  else if (status === 503) heading = "Service temporarily unavailable";

  const message =
    status === 503
      ? `${error.message} The request was not guessed or partially answered, because availability must never be misleading.`
      : error && error.message
        ? error.message
        : "Unexpected error.";

  return {
    title: "Problem · Equipment Lending",
    html: `
      <div class="route-view app-error" role="alert">
        <span class="icon-chip" aria-hidden="true">${icon("alert", 22)}</span>
        <div class="app-error__body">
          <h2>${esc(heading)}</h2>
          <p>${esc(message)}</p>
          ${status ? `<p><code>HTTP ${status}${error.code ? ` · ${esc(error.code)}` : ""}</code></p>` : ""}
          <button class="btn btn-primary" type="button" data-retry>${icon("refresh", 16)} Try again</button>
          <a class="btn btn-ghost" href="#/equipment">${icon("arrow-left", 15)} Back to equipment</a>
        </div>
      </div>`,
    mount() {
      const button = app.querySelector("[data-retry]");
      if (button) button.addEventListener("click", () => renderRoute());
    },
  };
}

function notFoundView() {
  return {
    title: "Not found · Equipment Lending",
    html: `<div class="route-view">
      ${emptyState({
        iconName: "search",
        title: "Page not found",
        text: "That route does not exist in this single-page app.",
        action: `<a class="btn btn-primary" href="#/equipment">${icon("arrow-left", 15)} Back to equipment</a>`,
      })}
    </div>`,
  };
}

/* ----------------------------------------------------------------- boot */
const confirmDialog = document.getElementById("confirm-dialog");
if (confirmDialog) {
  confirmDialog.addEventListener("click", (event) => {
    if (event.target === confirmDialog) confirmDialog.close("cancel");
  });
}

hydrateIcons(document);
window.addEventListener("hashchange", renderRoute);
renderRoute();
checkHealth();
window.setInterval(checkHealth, 30000);
