// Ink backdrop: a faint wall of code behind the page, fading out behind the reading column.
// Decoration only: hidden from screen readers and still (nothing moves).
//
// The app supplies the text, so the wall suits it (queries for a hunting tool, configuration
// for a server panel). Put it in a template anywhere in <body>; blank lines split snippets,
// and the words in data-keywords are drawn a little stronger:
//
//   <template data-ink-codewall data-keywords="select from where and or">
//   select name, count(*) from visits
//   where day > '2026-01-01'
//
//   # second snippet …
//   </template>
//   <script src="ink/ink-codewall.js"></script>
//
// Addresses, long hex strings, and 0x numbers are drawn in the signal colour. Keep them made up
// (documentation addresses, example domains): this is a picture, not data.
(() => {
  'use strict';

  const root = document.documentElement;
  const source = document.querySelector('template[data-ink-codewall]');
  if (!source) return;

  const SIZE = 12; // font size, in CSS pixels
  const LEADING = 20; // line height
  const COLUMN_CHARS = 58; // longest line drawn; longer ones are cut
  const GUTTER_CHARS = 4; // line numbers
  const GAP = 56; // between columns
  const STRENGTH = 0.42; // how strongly the code shows, before the fade
  const MIDDLE = 0.12; // how much is left behind the reading column
  const MIDDLE_NARROW = 0.06; // the same, when the reading column fills the window (phones)

  const SNIPPETS = source.content.textContent
    .replace(/^\n+|\s+$/g, '')
    .split(/\n\s*\n/)
    .map((block) => block.split('\n'))
    .filter((lines) => lines.some((l) => l.trim()));
  if (!SNIPPETS.length) return;
  const KEYWORDS = new Set((source.dataset.keywords || '').split(/\s+/).filter(Boolean));
  const SIGNAL = /^(?:\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\S*|[0-9a-f]{32,}|0x[0-9a-f]+)$/i;

  let canvas = null;
  let ctx = null;
  let colours = { ink: '#888', strong: '#aaa', signal: '#c33' };
  let queued = 0;

  function readColours() {
    const css = window.getComputedStyle(root);
    colours = {
      ink: css.getPropertyValue('--border').trim() || colours.ink,
      strong: css.getPropertyValue('--muted').trim() || colours.strong,
      signal: css.getPropertyValue('--sun').trim() || colours.signal,
    };
  }

  function mono() {
    const stack = window.getComputedStyle(root).getPropertyValue('--font-mono').trim();
    return `${SIZE}px ${stack || 'monospace'}`;
  }

  // The snippets one after another, with a blank line between, starting at a given one.
  function linesFrom(start) {
    const lines = [];
    for (let i = 0; i < SNIPPETS.length; i += 1) {
      lines.push(...SNIPPETS[(start + i) % SNIPPETS.length], '');
    }
    return lines;
  }

  function drawLine(text, x, y, charWidth) {
    const parts = text.slice(0, COLUMN_CHARS).split(/(\s+)/);
    const comment = /^\s*(?:\/\/|#|--)/.test(text);
    let at = x;
    for (const part of parts) {
      if (part.trim()) {
        if (comment) {
          ctx.fillStyle = colours.ink;
          ctx.globalAlpha = STRENGTH * 0.7;
        } else if (SIGNAL.test(part.replace(/[",;)]+$/, ''))) {
          ctx.fillStyle = colours.signal;
          ctx.globalAlpha = STRENGTH * 0.8;
        } else if (KEYWORDS.has(part)) {
          ctx.fillStyle = colours.strong;
          ctx.globalAlpha = STRENGTH * 0.6;
        } else {
          ctx.fillStyle = colours.ink;
          ctx.globalAlpha = STRENGTH;
        }
        ctx.fillText(part, at, y);
      }
      at += part.length * charWidth;
    }
  }

  // Lighten the code behind the reading column: fully there in the margins, mostly gone in
  // the middle, with soft edges.
  function fade(dpr) {
    const main = document.querySelector('main');
    if (!main) return;
    const box = main.getBoundingClientRect();
    const soft = 140;
    const w = canvas.width / dpr;
    const left = Math.max(0, box.left - soft / 2);
    const right = Math.min(w, box.right + soft / 2);
    if (right <= left) return;
    const g = ctx.createLinearGradient(left * dpr, 0, right * dpr, 0);
    const edge = Math.min(0.45, soft / Math.max(1, right - left));
    const gone = 1 - (box.width > w * 0.8 ? MIDDLE_NARROW : MIDDLE);
    g.addColorStop(0, 'rgba(0,0,0,0)');
    g.addColorStop(edge, `rgba(0,0,0,${gone})`);
    g.addColorStop(1 - edge, `rgba(0,0,0,${gone})`);
    g.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.save();
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.globalCompositeOperation = 'destination-out';
    ctx.globalAlpha = 1;
    ctx.fillStyle = g;
    ctx.fillRect(left * dpr, 0, (right - left) * dpr, canvas.height);
    ctx.restore();
  }

  function draw() {
    queued = 0;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = window.innerWidth;
    const h = window.innerHeight;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    ctx.font = mono();
    ctx.textBaseline = 'top';
    const charWidth = ctx.measureText('0').width || SIZE * 0.6;
    const columnWidth = (GUTTER_CHARS + 2 + COLUMN_CHARS) * charWidth;
    const columns = Math.max(1, Math.ceil((w + GAP) / (columnWidth + GAP)));
    const rows = Math.ceil(h / LEADING) + 1;

    for (let c = 0; c < columns; c += 1) {
      const x = 24 + c * (columnWidth + GAP);
      const lines = linesFrom(c * 2);
      const shift = (c * 7) % lines.length; // so neighbouring columns don't line up
      for (let r = 0; r < rows; r += 1) {
        const n = (r + shift) % lines.length;
        const y = 14 + r * LEADING;
        ctx.fillStyle = colours.ink;
        ctx.globalAlpha = STRENGTH * 0.5;
        ctx.fillText(String(n + 1).padStart(GUTTER_CHARS, ' '), x, y);
        drawLine(lines[n], x + (GUTTER_CHARS + 2) * charWidth, y, charWidth);
      }
    }
    ctx.globalAlpha = 1;
    fade(dpr);
    canvas.dataset.ready = 'true';
  }

  function schedule() {
    if (!queued) queued = window.requestAnimationFrame(draw);
  }

  function start() {
    canvas = document.createElement('canvas');
    canvas.className = 'ink-codewall';
    canvas.setAttribute('aria-hidden', 'true');
    document.body.prepend(canvas);
    ctx = canvas.getContext('2d');
    readColours();
    schedule();
    // Redraw in the other palette's colours, and once the mono font has loaded.
    new MutationObserver(() => {
      readColours();
      schedule();
    }).observe(root, { attributes: true, attributeFilter: ['data-palette', 'data-theme'] });
    window.addEventListener('resize', schedule);
    if (document.fonts) document.fonts.ready.then(schedule);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
