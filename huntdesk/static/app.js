// Small enhancements. Every page works without this file; it only adds conveniences.
(function () {
  "use strict";

  // Light and dark: ink-theme.js and ink.js (the switch in the top bar and in Settings).
  // Picking several cards: ink.js (form[data-ink-bulk]).

  // ---- The name in the corner: click it and Hunt Desk becomes ThruntPunt, and back ----
  // name.js applies the saved choice before the page paints.
  var brand = document.querySelector("[data-brand]");
  if (brand) {
    brand.addEventListener("click", function () {
      var root = document.documentElement;
      var swapped = root.getAttribute("data-name") !== "thruntpunt";
      try {
        if (swapped) localStorage.setItem("huntdesk-name", "thruntpunt");
        else localStorage.removeItem("huntdesk-name");
      } catch (e) { /* storage off: the change lasts until the page reloads */ }
      if (swapped) root.setAttribute("data-name", "thruntpunt");
      else root.removeAttribute("data-name");
    });
  }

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
