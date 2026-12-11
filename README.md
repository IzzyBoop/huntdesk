# Hunt Desk

Hunt Desk is a small app that runs on your own computer and turns the security blogs you follow
into threat-hunt leads. Bring your own feeds and your own Claude API key. Hunt Desk scores each
new article for hunt value, and when you pick one, Claude drafts a lead: a hypothesis, hunt steps
with pivots and tools, and IOCs, plus Sigma rules and Cortex XDR XQL queries when you ask. Export
any lead as a `.7z` hunt package to keep or hand to a teammate. Nothing leaves your computer
except requests to your feeds, the articles you pick, and Claude.

![The News page: articles from your feeds, scored by Claude for hunt value, with filters and charts](docs/images/news-light.png)

![A lead Claude wrote about a macOS infostealer: what happened, the hypothesis, and tabs for the hunt process, IOCs, Sigma, and XQL](docs/images/lead-dark.png)

![The Ink look: a Sigma rule that passed pySigma's checks, under a note to review rules before running them](docs/images/sigma-ink.jpg)

The screenshots use made-up sample articles. The lead and rule are real Claude output.

## Install

You need Python 3.12 or newer and one of two small installers: [uv](https://docs.astral.sh/uv/)
or [pipx](https://pipx.pypa.io). On a Mac with Homebrew, `brew install uv` gets you the first.
Then install Hunt Desk straight from GitHub:

```sh
uv tool install git+https://github.com/IzzyBoop/huntdesk
# or
pipx install git+https://github.com/IzzyBoop/huntdesk
```

Start it with `huntdesk`, then open <http://127.0.0.1:8742>. The app only listens on this
computer. The News page walks you through setup: add your Claude API key, add your feeds, and
describe what you defend.

To update, run `uv tool upgrade huntdesk` (or `pipx upgrade huntdesk`). To remove the app, run
`uv tool uninstall huntdesk` (or `pipx uninstall huntdesk`); your data stays in its folder until
you delete it.

The [guide](docs/GUIDE.md) covers the details: your API key and what Claude costs, importing
feeds, where your data lives, and restoring a backup.

## Features

- Import your feed reader's OPML export and pick which of its folders to add, or add one feed at
  a time by pasting its address. Importing again never adds duplicates.
- News list, newest first, with search, date, feed, hunt-value, and platform filters, paging,
  bulk dismiss (with undo), and clickable charts.
- Feeds are checked every hour while the app runs, or on demand with **Check feeds now**.
- Claude scores each new article for hunt value, with a reason and tags. Describe your
  environment in Settings to tune the scores.
- **Write lead** on any article: Claude writes a hypothesis, hunt steps, pivots, tools, and IOCs.
  Leads are only written when you ask.
- **Write a joint lead** from several articles, add more articles to a lead later, or write a lead
  from a link or pasted text for reports that aren't in your feeds.
- IOCs are extracted without AI, defanged, and come with search links you open yourself. Add,
  edit, and delete them by hand.
- Sigma rules and XQL queries on request. Sigma rules are validated with pySigma; XQL is checked
  for structure and unknown fields. Turn a Sigma rule into a matching XQL query (or the other way
  round) with one button.
- Thorough mode for Sigma and XQL, when a lead matters: Claude maps what the sources describe,
  writes rules for the gaps, and a second pass drops duplicates, fixes rules that won't run, and
  lists blind spots. It can also review the rules a lead already has and propose changes.
- Export leads as a `.7z` hunt package (Markdown, CSV, Sigma, and XQL files), with an optional
  password that also hides the file names. Packages carry each article's title and link, never
  its text, except text you pasted yourself.
- A Leads page to track each lead as New, Hunting, Done, or Dropped, with charts by hunt value,
  platform, and confidence.
- A daily spending limit for Claude ($2 to start), with today's estimated spend on News and in
  Settings.
- A backup of everything once a day, keeping the newest 14, plus **Back up now** in Settings.
- Clear explanations for feeds that can't be read (moved, retired, blocked, or too slow).
- Hunt Desk's own colours plus ten popular colour themes (Catppuccin, Rosé Pine, Nord, and more),
  each in light and dark, and an Ink look: black paper, bone ink, and a slowly turning globe.

## Privacy

Hunt Desk has no accounts, analytics, or trackers, and loads nothing from other websites. Your
feeds, leads, and settings stay in a folder on your computer that only your account can read.
The only things that leave are requests to the feeds you add, the pages of articles you pick,
and what Claude needs to score articles and write leads, which goes to Anthropic under your own
API key. The [guide](docs/GUIDE.md#what-leaves-your-computer) has the details.

## Build and test it yourself

```sh
git clone https://github.com/IzzyBoop/huntdesk.git huntdesk
cd huntdesk
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/python -m playwright install chromium
make check
```

`make check` runs formatting, lint, type checks, unit tests, and browser tests, and stops at the
first failure. Run your copy with `.venv/bin/huntdesk`. See [CONTRIBUTING.md](CONTRIBUTING.md)
before sending a change.

## Security, credits, and licence

- To report a security problem, see [SECURITY.md](SECURITY.md).
- Colour themes and map data come from other projects, credited in [CREDITS.md](CREDITS.md).
- Hunt Desk is released under the [MIT License](LICENSE).
