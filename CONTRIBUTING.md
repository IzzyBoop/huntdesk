# Contributing

Thanks for helping. Hunt Desk is small on purpose, so please open an issue to talk about a new
feature before building it. Bug fixes are welcome straight away.

## Setting up

```sh
git clone https://github.com/IzzyBoop/huntdesk.git huntdesk
cd huntdesk
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m playwright install chromium
```

Run your copy with `.venv/bin/huntdesk`. To try it without touching your real data, set
`HUNTDESK_DATA` to an empty folder first.

## Before you send a change

- Run `make check`. It runs formatting (ruff), lint (ruff), type checks (mypy, strict), unit
  tests, and browser tests (Playwright), and every one must pass.
- Add or update tests for every change in behaviour: unit tests for logic, browser tests for
  what someone does on a page. For a bug fix, add a test that fails without the fix.
- Tests never use the network, the real Claude API, or your real password store. The fixtures
  in `tests/fixtures` stand in for feeds and pages, and a fake AI stands in for Claude.
- Keep the change focused on one thing.

## Rules the app keeps

- Nothing is loaded from other websites: no CDNs, web fonts, analytics, or trackers. The fonts
  Hunt Desk uses ship inside it.
- Don't loosen the Content Security Policy. Find a way that fits within it.
- Text from the internet is untrusted. It goes to Claude only inside `untrusted_block`, and
  nothing Claude writes is ever run or followed.
- Logs never record article text, searches, or keys.
- Wording in the app is short, friendly, and plain, for the person using it. Every control has a
  label, and every page must pass the accessibility checks in light and dark.
- The look comes from Ink, a small design package copied into `huntdesk/static/ink` (its
  `VERSION` file says which copy). Don't edit those files here; put Hunt Desk's own styles in
  `huntdesk/static/app.css`.
- Claude's instructions live in `huntdesk/prompts`, as plain text.

## Commits and the changelog

- Commit messages use the conventional format, such as `fix(feeds): …` or `feat(export): …`,
  with a subject of 72 characters or fewer.
- Add a line to `CHANGELOG.md` for anything someone using the app would notice, written for
  them, in plain language. Put it above the release's last line, `- Removed Herobrine.`, which
  stays last.
- By sending a change, you agree to release it under the [MIT License](LICENSE).
