# Security

## Reporting a problem

Please report security problems privately, through
[**Report a vulnerability**](https://github.com/IzzyBoop/huntdesk/security/advisories/new) on
this repository's Security tab, rather than in a public issue. Say what you found, how to
reproduce it, and which version you're running (shown at the bottom of every page). You'll get a
reply as soon as I've had a chance to look, and credit in the changelog if you'd like it.

Only the latest version gets fixes.

## How Hunt Desk protects you

Hunt Desk reads text from the internet and hands it to an AI, so it's built to treat that text
as hostile.

- **Local only.** The app listens on 127.0.0.1, answers only requests addressed to this
  computer (which blocks DNS rebinding), and refuses form posts that don't come from its own
  pages.
- **Strict browser rules.** A Content Security Policy allows only Hunt Desk's own scripts and
  styles. Nothing is loaded from other websites, and there are no analytics or trackers.
- **Careful fetching.** Feeds and article pages are fetched over http or https only, with size
  and time limits. Addresses on your own network (private, loopback, and link-local) are
  refused, and checked again after every redirect.
- **Untrusted text stays data.** Article text goes to Claude inside a clearly marked block
  that's escaped so it can't pose as instructions. Hunt Desk never follows links or runs
  anything Claude writes. Sigma rules and XQL queries are labelled for review before you run
  them, because an article can hide text meant to mislead the AI.
- **Your key stays out of files.** A Claude API key saved in Settings goes to your computer's
  password store, never the database, log, backups, or exports.
- **Private data folder.** The database, backups, and log are readable only by your account.
  The log records timings, counts, and errors, never article text, searches, or your key.
- **IOC lookups are yours to make.** Indicators are defanged, and search links to services like
  VirusTotal only open when you click them. Nothing is uploaded automatically.

## Out of scope

- Someone who can already run programs as you on your computer.
- Rules and queries Claude writes that are wrong or misleading: review them before you run
  them, as the app asks.
