// The name in the corner: clicking it swaps Hunt Desk for ThruntPunt (an easter egg). This
// applies the saved choice before the page paints, so the name doesn't flicker; app.js does
// the swapping.
(function () {
  try {
    if (localStorage.getItem("huntdesk-name") === "thruntpunt") {
      document.documentElement.setAttribute("data-name", "thruntpunt");
    }
  } catch (e) { /* storage off: the usual name */ }
})();
