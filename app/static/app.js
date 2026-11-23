/* ==========================================================================
   Equipment Lending — progressive enhancement only.
   Nothing here is required for the forms, links, or REST API to work.
   ========================================================================== */
(function () {
  "use strict";

  var reduceMotion = window.matchMedia
    ? window.matchMedia("(prefers-reduced-motion: reduce)").matches
    : false;

  /* ------------------------------------------------------------ theme */
  var root = document.documentElement;
  var themeToggle = document.getElementById("theme-toggle");

  function themeTarget() {
    return root.dataset.theme === "light" ? "dark" : "light";
  }

  function syncThemeToggle() {
    if (!themeToggle) return;
    var next = themeTarget();
    themeToggle.setAttribute("aria-label", "Switch to " + next + " theme");
    themeToggle.setAttribute("title", "Switch to " + next + " theme");
    themeToggle.setAttribute("aria-pressed", root.dataset.theme === "light" ? "true" : "false");
  }

  if (themeToggle) {
    syncThemeToggle();
    themeToggle.addEventListener("click", function () {
      var next = themeTarget();
      root.dataset.theme = next;
      try {
        localStorage.setItem("lending-theme", next);
      } catch (error) {
        /* private mode: theme still changes for this page */
      }
      syncThemeToggle();
    });
  }

  /* ------------------------------------------------------ count-up stats */
  function countUp(element) {
    var target = Number(element.dataset.count || 0);
    if (!Number.isFinite(target)) return;
    if (reduceMotion || target === 0) {
      element.textContent = String(target);
      return;
    }
    var duration = 750;
    var start = null;
    function step(now) {
      if (start === null) start = now;
      var progress = Math.min(1, (now - start) / duration);
      var eased = 1 - Math.pow(1 - progress, 3);
      element.textContent = String(Math.round(target * eased));
      if (progress < 1) window.requestAnimationFrame(step);
    }
    element.textContent = "0";
    window.requestAnimationFrame(step);
  }

  document.querySelectorAll("[data-count]").forEach(countUp);

  /* ---------------------------------------------------- pointer spotlight */
  if (!reduceMotion && window.matchMedia && window.matchMedia("(hover: hover)").matches) {
    document.querySelectorAll("[data-glow]").forEach(function (card) {
      card.addEventListener("pointermove", function (event) {
        var rect = card.getBoundingClientRect();
        card.style.setProperty("--mx", event.clientX - rect.left + "px");
        card.style.setProperty("--my", event.clientY - rect.top + "px");
      });
    });
  }

  /* -------------------------------------------------- date range helpers */
  document.querySelectorAll("form").forEach(function (form) {
    var from = form.querySelector('input[name="from_date"], input[name="available_from"]');
    var to = form.querySelector('input[name="to_date"], input[name="available_to"]');
    if (!from || !to) return;

    function syncMin() {
      if (from.value) {
        to.min = from.value;
      } else {
        to.removeAttribute("min");
      }
    }

    from.addEventListener("input", syncMin);
    from.addEventListener("change", syncMin);
    syncMin();
  });

  /* ----------------------------------------------------- flash messages */
  document.querySelectorAll(".flash").forEach(function (flash) {
    var close = flash.querySelector(".flash-close");

    function dismiss() {
      if (flash.classList.contains("is-leaving")) return;
      flash.classList.add("is-leaving");
      window.setTimeout(function () {
        flash.remove();
      }, reduceMotion ? 0 : 260);
    }

    if (close) close.addEventListener("click", dismiss);

    var timeout = Number(flash.dataset.timeout || 6000);
    if (timeout > 0) window.setTimeout(dismiss, timeout);
  });

  /* --------------------------------------------------- confirm dialog */
  var dialog = document.getElementById("confirm-dialog");
  if (dialog && typeof dialog.showModal === "function") {
    var dialogText = dialog.querySelector("[data-confirm-text]");
    var pendingForm = null;

    /* Replace the no-JS native confirm fallback with the themed dialog. */
    document.querySelectorAll("form[data-confirm]").forEach(function (form) {
      form.removeAttribute("onsubmit");
    });

    document.addEventListener("submit", function (event) {
      var form = event.target.closest ? event.target.closest("form[data-confirm]") : null;
      if (!form || form.dataset.confirmed === "yes") return;

      event.preventDefault();
      pendingForm = form;
      if (dialogText) {
        dialogText.textContent = form.dataset.confirm || "This action cannot be undone.";
      }
      dialog.returnValue = "";
      dialog.showModal();
    });

    dialog.addEventListener("close", function () {
      var form = pendingForm;
      pendingForm = null;

      if (dialog.returnValue !== "confirm" || !form) return;

      form.dataset.confirmed = "yes";
      if (typeof form.requestSubmit === "function") {
        form.requestSubmit();
      } else {
        form.submit();
      }
      delete form.dataset.confirmed;
    });

    dialog.addEventListener("click", function (event) {
      if (event.target === dialog) dialog.close("cancel");
    });
  }
})();
