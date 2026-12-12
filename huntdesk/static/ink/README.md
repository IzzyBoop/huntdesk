# Ink

A quiet, print-like look for web apps: black paper and bone ink (or the reverse), a serif for names, a grotesk for reading, a mono for data, hairlines and square corners, and one burnt-orange signal colour.

It's plain CSS and a little plain JavaScript. There's no build step, nothing loads from another site, and it works under a strict Content Security Policy (`default-src 'none'` with `font-src 'self'`, no inline styles, Trusted Types).

## Files

| File | What it does |
| --- | --- |
| `tokens.css` | Every colour, size, and font, for both palettes |
| `fonts.css`, `fonts/` | Fraunces, Space Grotesk, and Space Mono (SIL Open Font License) |
| `base.css` | How plain HTML looks: type, links, focus, paper grain, skip link |
| `components.css` | Everything with an `ink-` class |
| `ink-theme.js` | Applies the saved light or dark choice before the page paints |
| `ink.js` | Behaviours switched on by `data-ink-*` attributes |
| `ink-icons.svg` | Line icons, used with `<svg class="ink-i"><use href="ink/ink-icons.svg#search"></use></svg>` |
| `ink-globe.js`, `ink-world.json` | The wireframe globe behind the page (Natural Earth outlines, public domain) |
| `ink-codewall.js` | The wall of code behind the page, drawn from a `<template data-ink-codewall>` you supply |
| `ink-grain.svg` | The paper grain |
| `VERSION` | Which Ink this copy is; written by `make sync` |

## Use it

```html
<head>
  <script src="ink/ink-theme.js" data-key="myapp"></script>
  <link rel="stylesheet" href="ink/tokens.css">
  <link rel="stylesheet" href="ink/fonts.css">
  <link rel="stylesheet" href="ink/base.css">
  <link rel="stylesheet" href="ink/components.css">
</head>
<body class="ink-app">
  …
  <div class="ink-status" role="status" aria-live="polite" data-ink-status></div>
  <script src="ink/ink.js"></script>
  <!-- One backdrop at most, optional: -->
  <script src="ink/ink-globe.js"></script>     <!-- with data-ink-globe on <main> -->
  <script src="ink/ink-codewall.js"></script>  <!-- with a <template data-ink-codewall> -->
  <!-- or no script at all: data-ink-glyph="墨" on <main> -->
</body>
```

## Rules it keeps

- Every class starts with `ink-`; states use ARIA attributes (`aria-current`, `aria-pressed`, `aria-sort`) or `is-` classes.
- Tones are the same everywhere: `is-bad`, `is-caution`, `is-good`, `is-info`, `is-signal`, or none for grey.
- Every text colour reads at 4.5:1 or better on every surface in both palettes, including inside tinted chips.
- Motion stops for people who ask for reduced motion; the top bar turns solid for people who ask for less transparency.
- Scripts build elements; they never parse HTML strings.
- Bars and other sizes come from SVG attributes or the CSSOM, never `style=""`.
- Chinese text uses the computer's own fonts (`--font-cjk-sans` and `--font-cjk-serif`); mark it with `lang="zh-Hant"` or `lang="zh-Hans"`.
- A form that asks something slow gets `data-ink-busy="Saving…"`: while it sends, ink.js announces that text, marks the form `aria-busy`, and ignores a second press.
- A box that scrolls (`.ink-code`, or an `.ink-table-wrap` with no buttons inside) gets `tabindex="0"` and an `aria-label`, so keyboard users can reach and scroll it.

## Updating it

This folder is a copy. Don't edit it in place: change Ink in its own repository, then run `make sync TO=<this folder>` there. A change made here is overwritten by the next sync.

The look-book in Ink's repository shows every part in both palettes.
