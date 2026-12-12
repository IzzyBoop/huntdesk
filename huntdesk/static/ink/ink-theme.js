// Ink theme: applies the saved light or dark choice before the page paints, so there's no
// flash of the wrong colours. Load it in <head>, without defer:
//
//   <script src="ink/ink-theme.js" data-key="myapp"></script>
//
// data-key names the localStorage entry ("<key>-theme"), so two apps on one address keep
// separate choices. The entry holds "light" or "dark"; missing means follow the computer.
// Sets data-palette="ink" or "ink-paper" and data-theme="light"/"dark" on <html>, and keeps
// them in step if the computer switches while the page is open.
(function () {
  'use strict';
  var root = document.documentElement;
  var me = document.currentScript;
  var key = ((me && me.getAttribute('data-key')) || 'ink') + '-theme';
  var systemDark = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;

  var fallback = null; // the choice, when storage is blocked

  function saved() {
    if (fallback) return fallback;
    try {
      var value = localStorage.getItem(key);
      return value === 'light' || value === 'dark' ? value : 'system';
    } catch (e) {
      return 'system'; // storage blocked: follow the computer
    }
  }

  function apply() {
    var mode = saved();
    var dark = mode === 'dark' || (mode === 'system' && !!systemDark && systemDark.matches);
    root.setAttribute('data-palette', dark ? 'ink' : 'ink-paper');
    root.setAttribute('data-theme', dark ? 'dark' : 'light');
    root.setAttribute('data-theme-mode', mode);
  }

  function set(mode) {
    try {
      if (mode === 'light' || mode === 'dark') localStorage.setItem(key, mode);
      else localStorage.removeItem(key);
    } catch (e) {
      fallback = mode; // storage blocked: the choice lasts until the page closes
    }
    apply();
  }

  apply();
  if (systemDark && systemDark.addEventListener) systemDark.addEventListener('change', apply);
  window.InkTheme = { apply: apply, set: set, mode: saved };
})();
