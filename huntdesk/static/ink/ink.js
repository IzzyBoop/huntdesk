// Ink behaviours, switched on by data- attributes so pages need no script of their own.
// Load at the end of <body>. Everything works on pages built by the server; nothing here
// fetches anything.
//
//   [data-ink-theme-switch]        buttons with data-mode="light|system|dark" inside
//   [data-ink-copy="text"]         copies the text ("@url" copies the page address)
//   table[data-ink-table]          header buttons sort; several <tbody> sort separately
//   [data-ink-filter="tableId"]    an input that hides rows not containing what's typed
//   [data-ink-count="tableId"]     shows "N rows" / "N of M rows"
//   [data-ink-columns="tableId"]   an empty box this fills with show/hide checkboxes
//   [data-ink-csv="tableId"]       downloads the rows and columns showing, as CSV
//   [data-ink-expand="boxId"]      opens or closes every <details> in the box
//   (any #link)                    opens the <details> the link points into
//   nav[data-ink-scrollspy]        marks the link (#id or data-spy) of the section being read
//   [data-ink-segmented]           buttons where one is pressed at a time
//   form[data-ink-busy="Saving…"]  while it sends: says so, and ignores a second press
//   [data-ink-dialog-open="id"]    opens the <dialog> with that id; [data-ink-dialog-close] shuts it
//   form[data-ink-bulk="ids"]      "N selected" and a select-all box for its checkboxes of that name
//   [data-ink-status]              where messages such as "Copied" are announced
(() => {
  'use strict';

  const $$ = (sel, el = document) => Array.from(el.querySelectorAll(sel));

  // ---------- Announcements ----------

  let statusTimer = 0;
  function announce(text, stay = false) {
    const box = document.querySelector('[data-ink-status]');
    if (!box) return;
    box.textContent = text;
    window.clearTimeout(statusTimer);
    if (stay) return;
    statusTimer = window.setTimeout(() => {
      box.textContent = '';
    }, 2200);
  }

  // ---------- Theme switch ----------

  function themeSwitches() {
    const mode = window.InkTheme ? window.InkTheme.mode() : 'system';
    for (const button of $$('[data-ink-theme-switch] [data-mode]')) {
      button.setAttribute('aria-pressed', String(button.dataset.mode === mode));
    }
  }
  document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-ink-theme-switch] [data-mode]');
    if (!button || !window.InkTheme) return;
    window.InkTheme.set(button.dataset.mode);
    themeSwitches();
    const names = { light: 'Light', dark: 'Dark', system: 'Same as this computer' };
    announce(`Theme: ${names[button.dataset.mode] || button.dataset.mode}`);
  });

  // ---------- Copy ----------

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (e) {
      // Older browsers, or a page not allowed the clipboard: copy through a hidden field.
      const area = document.createElement('textarea');
      area.value = text;
      area.setAttribute('readonly', '');
      area.className = 'ink-sr-only';
      document.body.append(area);
      area.select();
      let ok = false;
      try {
        ok = document.execCommand('copy');
      } catch (err) {
        ok = false;
      }
      area.remove();
      return ok;
    }
  }
  document.addEventListener('click', async (event) => {
    const button = event.target.closest('[data-ink-copy]');
    if (!button) return;
    const raw = button.dataset.inkCopy;
    const text = raw === '@url' ? window.location.href : raw;
    const ok = await copyText(text);
    announce(ok ? (raw === '@url' ? 'Link copied' : 'Copied') : "Couldn't copy. Select it and copy by hand.");
    if (ok) {
      button.classList.add('is-done');
      window.setTimeout(() => button.classList.remove('is-done'), 1200);
    }
  });

  // ---------- Tables ----------

  function cellValue(cell) {
    if (!cell) return '';
    return (cell.dataset.sort ?? cell.textContent).trim();
  }

  // Rows that hold data (not divider rows).
  function dataRows(body) {
    return $$(':scope > tr', body).filter((tr) => !tr.classList.contains('ink-table-divider'));
  }

  function sortTable(table, th) {
    const headers = $$('thead th', table);
    const index = headers.indexOf(th);
    const next = th.getAttribute('aria-sort') === 'ascending' ? 'descending' : 'ascending';
    for (const other of headers) if (other !== th && other.hasAttribute('aria-sort')) other.setAttribute('aria-sort', 'none');
    th.setAttribute('aria-sort', next);
    const numeric = th.dataset.type === 'num';
    const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });
    const dir = next === 'ascending' ? 1 : -1;
    for (const body of $$(':scope > tbody', table)) {
      const rows = dataRows(body);
      rows.sort((a, b) => {
        const x = cellValue(a.children[index]);
        const y = cellValue(b.children[index]);
        // Empty cells ("—") go last whichever way the column is sorted.
        const ex = x === '' || x === '—';
        const ey = y === '' || y === '—';
        if (ex !== ey) return ex ? 1 : -1;
        if (numeric) return (parseFloat(x) - parseFloat(y)) * dir;
        return collator.compare(x, y) * dir;
      });
      for (const row of rows) body.append(row);
    }
    pageTable(table, Number(table.dataset.inkPage || 1));
    const label = th.textContent.trim();
    announce(`Sorted by ${label}, ${next === 'ascending' ? 'A to Z, low to high' : 'Z to A, high to low'}`);
  }

  document.addEventListener('click', (event) => {
    const button = event.target.closest('table[data-ink-table] thead th button');
    if (!button) return;
    sortTable(button.closest('table'), button.closest('th'));
  });

  function countRows(table) {
    const all = $$(':scope > tbody', table).flatMap(dataRows);
    const shown = all.filter((tr) => !tr.hasAttribute('data-ink-out'));
    for (const out of $$(`[data-ink-count="${table.id}"]`)) {
      const noun = out.dataset.noun || 'rows';
      const one = out.dataset.one || noun.replace(/s$/, '');
      const word = all.length === 1 ? one : noun;
      out.textContent = shown.length === all.length ? `${all.length} ${word}` : `${shown.length} of ${all.length} ${word}`;
    }
  }

  function filterTable(table, query) {
    const words = query.toLowerCase().split(/\s+/).filter(Boolean);
    for (const body of $$(':scope > tbody', table)) {
      let any = false;
      for (const row of dataRows(body)) {
        const text = row.textContent.toLowerCase();
        const match = words.every((w) => text.includes(w));
        row.toggleAttribute('data-ink-out', !match);
        any = any || match;
      }
      for (const divider of $$(':scope > tr.ink-table-divider', body)) divider.hidden = !any;
    }
    countRows(table);
    pageTable(table, 1);
  }

  // Paging: a table with data-ink-page-size="10" shows that many matching rows at a time,
  // with Previous / Next in <nav data-ink-pager="table-id">. Without scripts, every row shows.
  // Search picks the rows first (data-ink-out), then paging splits what's left.
  function pageTable(table, wanted) {
    const size = Number(table.dataset.inkPageSize || 0);
    const rows = $$(':scope > tbody', table).flatMap(dataRows);
    const matching = rows.filter((tr) => !tr.hasAttribute('data-ink-out'));
    for (const row of rows) row.hidden = row.hasAttribute('data-ink-out');
    if (!size) return;
    const pages = Math.max(1, Math.ceil(matching.length / size));
    const page = Math.min(Math.max(1, wanted), pages);
    table.dataset.inkPage = String(page);
    matching.forEach((row, i) => {
      row.hidden = i < (page - 1) * size || i >= page * size;
    });
    // A divider row heads its group: show it only when some of the group is on this page.
    for (const body of $$(':scope > tbody', table)) {
      const any = dataRows(body).some((tr) => !tr.hidden);
      for (const divider of $$(':scope > tr.ink-table-divider', body)) divider.hidden = !any;
    }
    for (const nav of $$(`[data-ink-pager="${table.id}"]`)) {
      nav.hidden = pages === 1;
      nav.replaceChildren();
      const step = (label, by, off) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'ink-button is-small is-quiet';
        button.textContent = label;
        button.dataset.inkPageStep = String(by);
        button.disabled = off;
        return button;
      };
      const where = document.createElement('span');
      where.className = 'ink-small ink-muted';
      where.textContent = `Page ${page} of ${pages}`;
      nav.append(step('← Previous', -1, page === 1), where, step('Next →', 1, page === pages));
    }
  }

  document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-ink-pager] [data-ink-page-step]');
    if (!button) return;
    const nav = button.closest('[data-ink-pager]');
    const table = document.getElementById(nav.dataset.inkPager);
    if (!table) return;
    pageTable(table, Number(table.dataset.inkPage || 1) + Number(button.dataset.inkPageStep));
    const where = nav.querySelector('span');
    announce(where ? where.textContent : '');
    // Keep focus on the pager when the button pressed has just been switched off.
    const same = nav.querySelector(`[data-ink-page-step="${button.dataset.inkPageStep}"]`);
    (same && !same.disabled ? same : nav.querySelector('button:not([disabled])'))?.focus();
  });

  document.addEventListener('input', (event) => {
    const input = event.target.closest('[data-ink-filter]');
    if (!input) return;
    const table = document.getElementById(input.dataset.inkFilter);
    if (table) filterTable(table, input.value);
  });

  function setColumn(table, index, show) {
    for (const row of $$('tr', table)) {
      if (row.classList.contains('ink-table-divider')) continue;
      const cell = row.children[index];
      if (cell) cell.hidden = !show;
    }
  }

  function columnPickers() {
    for (const box of $$('[data-ink-columns]')) {
      const table = document.getElementById(box.dataset.inkColumns);
      if (!table || box.dataset.ready) continue;
      box.dataset.ready = 'true';
      const headers = $$('thead th', table);
      const counter = document.querySelector(`[data-ink-columns-count="${table.id}"]`);
      const update = () => {
        if (!counter) return;
        const on = headers.filter((th) => !th.hidden).length;
        counter.textContent = `${on}/${headers.length}`;
      };
      headers.forEach((th, index) => {
        const name = th.textContent.trim() || th.getAttribute('aria-label') || `Column ${index + 1}`;
        const label = document.createElement('label');
        const check = document.createElement('input');
        check.type = 'checkbox';
        check.checked = !th.hidden;
        check.addEventListener('change', () => {
          // Keep at least one column showing.
          if (!check.checked && headers.filter((h) => !h.hidden).length <= 1) {
            check.checked = true;
            announce('At least one column stays showing');
            return;
          }
          setColumn(table, index, check.checked);
          update();
        });
        label.append(check, document.createTextNode(` ${name}`));
        box.append(label);
        if (th.hidden) setColumn(table, index, false);
      });
      update();
    }
  }

  // Spreadsheet apps run cells that start with = + - @ as formulas; a leading ' stops that.
  function csvCell(text) {
    let value = text.replace(/\s+/g, ' ').trim();
    if (/^[=+\-@\t\r]/.test(value)) value = `'${value}`;
    return /[",\n]/.test(value) ? `"${value.replace(/"/g, '""')}"` : value;
  }

  function downloadCsv(table, filename) {
    const headers = $$('thead th', table);
    const keep = headers.map((th) => !th.hidden);
    const lines = [headers.filter((_, i) => keep[i]).map((th) => csvCell(th.textContent)).join(',')];
    for (const body of $$(':scope > tbody', table)) {
      for (const row of dataRows(body)) {
        if (row.hasAttribute('data-ink-out')) continue; // every page, but only search matches
        const cells = Array.from(row.children).filter((_, i) => keep[i]);
        lines.push(cells.map((td) => csvCell(td.dataset.csv ?? td.textContent)).join(','));
      }
    }
    const blob = new Blob([`${lines.join('\r\n')}\r\n`], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    document.body.append(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    announce(`Downloaded ${filename}`);
  }

  document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-ink-csv]');
    if (!button) return;
    const table = document.getElementById(button.dataset.inkCsv);
    if (table) downloadCsv(table, button.dataset.filename || `${table.id}.csv`);
  });

  // ---------- Folds ----------

  document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-ink-expand]');
    if (!button) return;
    const box = document.getElementById(button.dataset.inkExpand);
    if (!box) return;
    const folds = $$('details', box);
    const open = !folds.every((d) => d.open);
    for (const d of folds) d.open = open;
    const label = button.querySelector('[data-label]') || button;
    label.textContent = open ? button.dataset.closeLabel || 'Collapse all' : button.dataset.openLabel || 'Expand all';
  });

  // A link to something inside a closed <details> opens it (and any folds around it).
  function openTarget() {
    const id = decodeURIComponent(window.location.hash.slice(1));
    const target = id && document.getElementById(id);
    if (!target) return;
    for (let d = target.closest('details'); d; d = d.parentElement && d.parentElement.closest('details')) d.open = true;
  }
  window.addEventListener('hashchange', openTarget);

  // ---------- Busy forms ----------

  // A form that takes a while (it asks other services) says it's working and can't be sent
  // twice. The page that comes back replaces all of this.
  document.addEventListener('submit', (event) => {
    const form = event.target.closest('form[data-ink-busy]');
    if (!form || event.defaultPrevented) return;
    if (form.getAttribute('aria-busy') === 'true') {
      event.preventDefault();
      return;
    }
    form.setAttribute('aria-busy', 'true');
    for (const button of $$('button[type="submit"], button:not([type])', form)) {
      button.setAttribute('aria-disabled', 'true');
    }
    announce(form.dataset.inkBusy || 'Working…', true);
  });

  // Coming back to the page from the browser's history shows it ready again.
  window.addEventListener('pageshow', () => {
    for (const form of $$('form[data-ink-busy][aria-busy]')) {
      form.removeAttribute('aria-busy');
      for (const button of $$('[aria-disabled]', form)) button.removeAttribute('aria-disabled');
    }
    const box = document.querySelector('[data-ink-status]');
    if (box) box.textContent = '';
  });

  // ---------- Menus ----------

  // Close drop-downs on a click elsewhere or on Escape.
  document.addEventListener('click', (event) => {
    for (const menu of $$('details.ink-menu[open]')) if (!menu.contains(event.target)) menu.open = false;
  });
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape') return;
    for (const menu of $$('details.ink-menu[open]')) {
      menu.open = false;
      menu.querySelector('summary')?.focus();
    }
  });

  // ---------- Segmented ----------

  document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-ink-segmented] button');
    if (!button || button.closest('[data-ink-theme-switch]')) return;
    const group = button.closest('[data-ink-segmented]');
    for (const other of $$('button', group)) other.setAttribute('aria-pressed', String(other === button));
    group.dispatchEvent(new CustomEvent('ink-change', { bubbles: true, detail: { value: button.value } }));
  });

  // ---------- Scrollspy ----------

  function scrollspy() {
    for (const nav of $$('nav[data-ink-scrollspy]')) {
      // A link follows the section its #hash names, or the one named by data-spy (for links
      // that go elsewhere when clicked but stand for a section of this page).
      const idOf = (a) => {
        if (a.dataset.spy) return a.dataset.spy;
        const href = a.getAttribute('href') || '';
        return href.startsWith('#') && href.length > 1 ? decodeURIComponent(href.slice(1)) : '';
      };
      const links = $$('a', nav).filter(idOf);
      const targets = links.map((a) => document.getElementById(idOf(a)));
      if (!targets.some(Boolean) || !('IntersectionObserver' in window)) continue;
      const visible = new Set();
      const mark = () => {
        // The first section on screen, in page order.
        const index = targets.findIndex((t) => t && visible.has(t));
        links.forEach((a, i) => {
          if (i === index) a.setAttribute('aria-current', 'location');
          else a.removeAttribute('aria-current');
        });
      };
      const observer = new IntersectionObserver(
        (entries) => {
          for (const e of entries) {
            if (e.isIntersecting) visible.add(e.target);
            else visible.delete(e.target);
          }
          mark();
        },
        { rootMargin: '-80px 0px -45% 0px' },
      );
      for (const t of targets) if (t) observer.observe(t);
    }
  }

  // ---------- Dialogs ----------

  // A real <dialog>, opened as a modal: the browser keeps focus inside it, closes it on
  // Escape, and puts focus back on the button that opened it.
  document.addEventListener('click', (e) => {
    const opener = e.target.closest('[data-ink-dialog-open]');
    if (opener) {
      const dialog = document.getElementById(opener.dataset.inkDialogOpen);
      if (dialog && typeof dialog.showModal === 'function' && !dialog.open) {
        e.preventDefault();
        dialog.showModal();
      }
      return;
    }
    const closer = e.target.closest('[data-ink-dialog-close]');
    if (closer) {
      const dialog = closer.closest('dialog');
      if (dialog) {
        e.preventDefault();
        dialog.close(closer.value || '');
      }
    }
  });

  // ---------- Picking several ----------

  // A form of cards (or rows) with checkboxes named in data-ink-bulk ("ids" if it's empty):
  // keeps "N selected" up to date and makes the [data-ink-select-all] box tick, untick, or show
  // "some" for every box on the page.
  // Buttons marked data-ink-needs-pick stay off until something is picked.
  function bulkForms() {
    for (const form of $$('form[data-ink-bulk]')) {
      const all = form.querySelector('[data-ink-select-all]');
      const count = form.querySelector('[data-ink-selected-count]');
      const name = form.dataset.inkBulk || 'ids';
      const boxes = () => $$('input[type="checkbox"]', form).filter((b) => b.name === name);
      const update = () => {
        const picked = boxes().filter((b) => b.checked).length;
        if (count) count.textContent = picked ? `${picked} selected` : 'None selected';
        if (all) {
          all.checked = picked > 0 && picked === boxes().length;
          all.indeterminate = picked > 0 && picked < boxes().length;
        }
        for (const button of $$('[data-ink-needs-pick]', form)) button.disabled = picked === 0;
      };
      if (all) {
        all.addEventListener('change', () => {
          for (const box of boxes()) box.checked = all.checked;
          update();
        });
      }
      form.addEventListener('change', (e) => {
        if (e.target.name === name) update();
      });
      update();
    }
  }

  // ---------- Start ----------

  function start() {
    themeSwitches();
    columnPickers();
    for (const table of $$('table[data-ink-table][id]')) {
      countRows(table);
      pageTable(table, 1);
    }
    scrollspy();
    openTarget();
    bulkForms();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
