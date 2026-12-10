// Small enhancements. Every page works without this file; it only adds conveniences.
(function () {
  "use strict";

  // ---- Light or dark (the header button), and Settings → Appearance ----
  // theme.js reads what's stored here and sets the palette; see the notes at its top.
  var order = ["system", "light", "dark"];
  function stored(key) {
    try { return localStorage.getItem(key) || ""; } catch (e) { return ""; }
  }
  function store(key, value) {
    try {
      if (value) localStorage.setItem(key, value);
      else localStorage.removeItem(key);
    } catch (e) { /* storage off: the change lasts until the page reloads */ }
  }
  var toggle = document.querySelector("[data-theme-toggle]");
  var label = document.querySelector("[data-theme-label]");
  var modeSelect = document.querySelector("[data-appearance-mode]");
  function currentMode() {
    var mode = stored("huntdesk-theme");
    return mode === "light" || mode === "dark" ? mode : "system";
  }
  function showMode() {
    if (label) label.textContent = "Theme: " + currentMode();
    if (modeSelect) modeSelect.value = currentMode();
  }
  function applyTheme() {
    if (window.huntdeskApplyTheme) window.huntdeskApplyTheme();
    showMode();
  }
  if (toggle) {
    toggle.addEventListener("click", function () {
      var next = order[(order.indexOf(currentMode()) + 1) % order.length];
      store("huntdesk-theme", next === "system" ? "" : next);
      applyTheme();
    });
  }
  showMode();

  // ---- The name in the corner: click it and Hunt Desk becomes ThruntPunt, and back ----
  var brand = document.querySelector("[data-brand]");
  if (brand) {
    brand.addEventListener("click", function () {
      store("huntdesk-name", stored("huntdesk-name") === "thruntpunt" ? "" : "thruntpunt");
      applyTheme();
    });
  }

  var appearance = document.querySelector("[data-appearance]");
  if (appearance) {
    var look = appearance.querySelector("[data-appearance-look]");
    var family = appearance.querySelector("[data-appearance-family]");
    var variant = appearance.querySelector("[data-appearance-variant]");
    var variantField = appearance.querySelector("[data-appearance-variant-field]");
    var classicOnly = appearance.querySelector("[data-appearance-classic]");
    var chosenFamily = function () { return family.options[family.selectedIndex]; };
    var fillVariants = function (wanted) {
      var option = chosenFamily();
      var ids = (option.getAttribute("data-dark") || "").split(" ");
      var names = (option.getAttribute("data-dark-names") || "").split("|");
      variant.textContent = "";
      ids.forEach(function (id, i) {
        var item = document.createElement("option");
        item.value = id;
        item.textContent = names[i] || id;
        variant.appendChild(item);
      });
      variant.value = ids.indexOf(wanted) >= 0 ? wanted : ids[0];
      variantField.hidden = ids.length < 2;
    };
    var save = function () {
      store("huntdesk-style", look.value === "ink" ? "ink" : "");
      store("huntdesk-light", chosenFamily().getAttribute("data-light"));
      store("huntdesk-dark", variant.value);
      classicOnly.hidden = look.value === "ink";
      applyTheme();
    };
    // Show what's saved, then save whatever changes.
    look.value = stored("huntdesk-style") === "ink" ? "ink" : "classic";
    var savedLight = stored("huntdesk-light");
    Array.prototype.forEach.call(family.options, function (option) {
      if (option.getAttribute("data-light") === savedLight) family.value = option.value;
    });
    fillVariants(stored("huntdesk-dark"));
    classicOnly.hidden = look.value === "ink";
    appearance.hidden = false;
    look.addEventListener("change", save);
    variant.addEventListener("change", save);
    family.addEventListener("change", function () {
      fillVariants("");
      save();
    });
    if (modeSelect) {
      modeSelect.addEventListener("change", function () {
        store("huntdesk-theme", modeSelect.value === "system" ? "" : modeSelect.value);
        applyTheme();
      });
    }
  }

  // ---- Select all / selected count ----
  document.querySelectorAll("form[data-bulk]").forEach(function (form) {
    var all = form.querySelector("[data-select-all]");
    var count = form.querySelector("[data-selected-count]");
    var boxes = function () { return form.querySelectorAll('input[name="ids"]'); };
    function update() {
      var picked = Array.prototype.filter.call(boxes(), function (b) { return b.checked; }).length;
      if (count) count.textContent = picked ? picked + " selected" : "";
      if (all) {
        all.checked = picked > 0 && picked === boxes().length;
        all.indeterminate = picked > 0 && picked < boxes().length;
      }
    }
    if (all) {
      all.addEventListener("change", function () {
        boxes().forEach(function (b) { b.checked = all.checked; });
        update();
      });
    }
    form.addEventListener("change", function (e) {
      if (e.target && e.target.name === "ids") update();
    });
    update();
  });

  // ---- Live feed-refresh status ----
  var status = document.querySelector("[data-refresh-status]");
  var button = document.querySelector("[data-refresh-button]");
  function poll() {
    fetch("/status", { headers: { Accept: "application/json" } })
      .then(function (r) { return r.json(); })
      .then(function (s) {
        if (s.running) {
          setTimeout(poll, 2000);
          return;
        }
        if (status) {
          status.textContent = s.message ? s.message + " " : "";
          if (s.link) {
            var link = document.createElement("a");
            link.href = s.link;
            link.textContent = s.link_text;
            status.appendChild(link);
          }
        }
        if (button) {
          button.disabled = false;
          button.textContent = "Check feeds now";
        }
      })
      .catch(function () { setTimeout(poll, 5000); });
  }
  if (status && status.hasAttribute("data-polling")) poll();

  // ---- Lead being written: show progress, reload when it's done ----
  // Each check gives up after 8 seconds, so one lost request can't stop the page for good.
  // After 30 seconds with no answer, say so; the checks keep going either way.
  var leadProgress = document.querySelector("[data-lead-progress]");
  var leadStalled = document.querySelector("[data-lead-stalled]");
  var lastHeard = Date.now();
  function pollLead() {
    var controller = window.AbortController ? new AbortController() : null;
    var giveUp = controller ? setTimeout(function () { controller.abort(); }, 8000) : null;
    fetch(leadProgress.getAttribute("data-lead-progress"), {
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal: controller ? controller.signal : undefined
    })
      .then(function (r) { return r.json(); })
      .then(function (s) {
        clearTimeout(giveUp);
        lastHeard = Date.now();
        if (leadStalled) leadStalled.hidden = true;
        if (!s.busy) {
          window.location.reload();
          return;
        }
        if (s.message && leadProgress.textContent !== s.message) leadProgress.textContent = s.message;
        setTimeout(pollLead, 2000);
      })
      .catch(function () {
        clearTimeout(giveUp);
        if (leadStalled && Date.now() - lastHeard > 30000) leadStalled.hidden = false;
        setTimeout(pollLead, 3000);
      });
  }
  if (leadProgress) setTimeout(pollLead, 1000);

  // ---- Copy buttons ----
  var result = document.querySelector('.status[aria-label="Result"]');
  document.querySelectorAll("[data-copy]").forEach(function (button) {
    button.addEventListener("click", function () {
      var source = document.querySelector(button.getAttribute("data-copy"));
      if (!source || !navigator.clipboard) return;
      navigator.clipboard.writeText(source.textContent.replace(/\n+$/, "\n")).then(
        function () { if (result) result.textContent = "Copied to the clipboard."; },
        function () { if (result) result.textContent = "Couldn’t copy. Select the text and copy it by hand."; }
      );
    });
  });

  // ---- Folding sections that remember whether they were open ----
  document.querySelectorAll("details[data-remember]").forEach(function (details) {
    var key = "huntdesk-open-" + details.getAttribute("data-remember");
    try {
      if (localStorage.getItem(key) === "closed") details.open = false;
    } catch (e) { /* storage off: just use the default */ }
    details.addEventListener("toggle", function () {
      try {
        if (details.open) localStorage.removeItem(key);
        else localStorage.setItem(key, "closed");
      } catch (e) { /* ignore */ }
    });
  });
})();
