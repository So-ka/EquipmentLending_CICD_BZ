/* Presentation helpers: escaping, toasts, the confirm dialog, small animations. */
import { icon } from "./icons.js";

const ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };

export function esc(value) {
  return String(value === null || value === undefined ? "" : value).replace(
    /[&<>"']/g,
    (character) => ESCAPES[character]
  );
}

export function pluralize(count, singular, plural) {
  return `${count} ${count === 1 ? singular : plural || `${singular}s`}`;
}

const REDUCED_MOTION =
  window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/* --------------------------------------------------------------- toasts */
export function toast(message, kind = "ok") {
  const stack = document.getElementById("toast-stack");
  if (!stack) return;

  const element = document.createElement("div");
  element.className = `flash ${kind === "error" ? "error" : "ok"}${kind === "error" ? " flash--sticky" : ""}`;
  element.setAttribute("role", kind === "error" ? "alert" : "status");
  element.innerHTML =
    `<span class="flash-icon">${icon(kind === "error" ? "alert" : "check", 16)}</span>` +
    `<span class="flash-text">${esc(message)}</span>` +
    `<button class="flash-close" type="button" aria-label="Dismiss message">${icon("x", 14)}</button>`;
  stack.appendChild(element);

  let removed = false;
  function dismiss() {
    if (removed) return;
    removed = true;
    element.classList.add("is-leaving");
    window.setTimeout(() => element.remove(), REDUCED_MOTION ? 0 : 260);
  }

  element.querySelector(".flash-close").addEventListener("click", dismiss);
  const timeout = kind === "error" ? 9000 : 5500;
  window.setTimeout(dismiss, timeout);
}

/* ------------------------------------------------------- confirm dialog */
export function confirmAction({ title = "Are you sure?", text, confirmLabel = "Yes, continue" } = {}) {
  const dialog = document.getElementById("confirm-dialog");
  if (!dialog || typeof dialog.showModal !== "function") {
    return Promise.resolve(window.confirm(text || title));
  }

  dialog.querySelector("#confirm-title").textContent = title;
  dialog.querySelector("[data-confirm-text]").textContent =
    text || "This action cannot be undone.";
  dialog.querySelector("[data-confirm-button]").textContent = confirmLabel;
  dialog.returnValue = "";

  return new Promise((resolve) => {
    function onClose() {
      dialog.removeEventListener("close", onClose);
      resolve(dialog.returnValue === "confirm");
    }
    dialog.addEventListener("close", onClose);
    dialog.showModal();
  });
}

/* ------------------------------------------------------------ animation */
export function countUp(element) {
  const target = Number(element.dataset.count || 0);
  if (!Number.isFinite(target)) return;
  // Show the final value immediately; the animation starts only once a frame
  // actually runs. Background tabs, headless browsers and reduced-motion users
  // then never see a misleading zero.
  element.textContent = String(target);
  if (REDUCED_MOTION || target === 0) return;
  const duration = 700;
  let start = null;
  let settled = false;
  function settle() {
    if (settled) return;
    settled = true;
    element.textContent = String(target);
  }
  // Frames can be throttled (background tabs, headless screenshots). The timer
  // guarantees the real number is shown even if the animation never finishes.
  const guard = window.setTimeout(settle, duration + 150);
  function step(now) {
    if (settled) return;
    if (start === null) {
      start = now;
      element.textContent = "0";
    }
    const progress = Math.min(1, (now - start) / duration);
    const eased = 1 - Math.pow(1 - progress, 3);
    element.textContent = String(Math.round(target * eased));
    if (progress < 1) {
      window.requestAnimationFrame(step);
    } else {
      window.clearTimeout(guard);
      settle();
    }
  }
  window.requestAnimationFrame(step);
}

export function animateCounters(root) {
  root.querySelectorAll("[data-count]").forEach(countUp);
}

export function attachSpotlight(root) {
  if (REDUCED_MOTION || !window.matchMedia || !window.matchMedia("(hover: hover)").matches) {
    return;
  }
  root.querySelectorAll("[data-glow]").forEach((card) => {
    card.addEventListener("pointermove", (event) => {
      const rect = card.getBoundingClientRect();
      card.style.setProperty("--mx", `${event.clientX - rect.left}px`);
      card.style.setProperty("--my", `${event.clientY - rect.top}px`);
    });
  });
}

/* ----------------------------------------------------------- form utils */
export function setBusy(button, busy) {
  if (!button) return;
  if (busy) {
    button.dataset.label = button.innerHTML;
    button.setAttribute("aria-busy", "true");
    button.innerHTML = `${icon("refresh", 16)} Working…`;
  } else {
    button.removeAttribute("aria-busy");
    if (button.dataset.label) button.innerHTML = button.dataset.label;
  }
}

export function guardDateRanges(root) {
  root.querySelectorAll("form").forEach((form) => {
    const pairs = [
      ['input[name="from_date"]', 'input[name="to_date"]'],
      ['input[name="available_from"]', 'input[name="available_to"]'],
    ];
    pairs.forEach(([fromSelector, toSelector]) => {
      const from = form.querySelector(fromSelector);
      const to = form.querySelector(toSelector);
      if (!from || !to) return;
      function sync() {
        if (from.value) to.min = from.value;
        else to.removeAttribute("min");
      }
      from.addEventListener("input", sync);
      from.addEventListener("change", sync);
      sync();
    });
  });
}

/* --------------------------------------------------------------- dates */
const DATE_FORMAT = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  year: "numeric",
});

export function formatDate(value) {
  if (!value) return "";
  const parsed = new Date(`${value}T00:00:00`);
  return Number.isNaN(parsed.getTime()) ? String(value) : DATE_FORMAT.format(parsed);
}

export function formatRange(from, to) {
  return `${formatDate(from)} → ${formatDate(to)}`;
}

/* --------------------------------------------------------------- misc */
export function initials(name) {
  const text = String(name || "?").trim();
  return text ? text[0].toUpperCase() : "?";
}
