// Applies the saved look before the page paints, so there's no flash of the wrong colours.
//   huntdesk-theme   "light" or "dark" (missing: follow the system)
//   huntdesk-style   "ink" for the Ink look (missing: Classic)
//   huntdesk-light   the colour theme's light palette, e.g. "nord-light" (missing: Hunt Desk's own)
//   huntdesk-dark    the colour theme's dark palette, e.g. "nord"
//   huntdesk-name    "thruntpunt" when the name in the corner has been clicked (an easter egg)
// Settings → Appearance writes these. The palettes themselves are in themes.css.
(function () {
  var root = document.documentElement;
  var systemDark = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
  function read(key) {
    try {
      var value = localStorage.getItem(key);
      return value && /^[a-z0-9-]{1,40}$/.test(value) ? value : "";
    } catch (e) {
      return ""; // storage unavailable: Hunt Desk's own colours, following the system
    }
  }
  function apply() {
    var mode = read("huntdesk-theme");
    if (mode === "light" || mode === "dark") root.setAttribute("data-theme", mode);
    else root.removeAttribute("data-theme");
    var dark = mode === "dark" || (mode !== "light" && !!systemDark && systemDark.matches);
    var ink = read("huntdesk-style") === "ink";
    var palette = ink ? (dark ? "ink" : "ink-paper") : read(dark ? "huntdesk-dark" : "huntdesk-light");
    if (ink) root.setAttribute("data-style", "ink");
    else root.removeAttribute("data-style");
    if (palette) root.setAttribute("data-palette", palette);
    else root.removeAttribute("data-palette");
    if (read("huntdesk-name") === "thruntpunt") root.setAttribute("data-name", "thruntpunt");
    else root.removeAttribute("data-name");
  }
  apply();
  window.huntdeskApplyTheme = apply;
  if (systemDark && systemDark.addEventListener) systemDark.addEventListener("change", apply);
})();
