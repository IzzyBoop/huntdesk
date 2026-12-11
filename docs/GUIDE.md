# Hunt Desk guide

The [README](../README.md) covers installing. This guide covers everything after that.

## Starting Hunt Desk

Run `huntdesk` and open <http://127.0.0.1:8742>. To use another port, run
`huntdesk --port 8800`. Hunt Desk only listens on this computer, so other machines on your
network can't reach it. Press Ctrl+C in the terminal to stop it.

On a fresh install, the News page shows a short "Get started" checklist. Each step ticks itself
off as you do it.

## Your Claude API key

Scoring and lead writing use your own Claude API key, so you pay Anthropic directly for what
you use. Create a key in the Claude Console, then paste it into **Settings → Claude API key**.

- Hunt Desk checks the key with Anthropic before saving it.
- It keeps the key in your computer's password store (the Keychain on a Mac), never in its
  database, log, backups, or exports, and only ever shows the last four characters.
- **Test** checks a saved key again, and **Remove** deletes it from the password store.
- You can also sign in with `ant auth login` or set `ANTHROPIC_API_KEY` instead. A key saved in
  Settings is used first.

Without a key, the news list still works; scoring and lead writing are switched off.

### What Claude costs

- Scoring an article costs a tiny fraction of a cent.
- Writing a lead usually costs 20 to 50 cents. Sigma rules, XQL queries, and updates cost a few
  cents to a few tens of cents each.
- Thorough mode for Sigma rules or XQL queries usually costs 75 cents to $2 a time, and reviewing
  the ones a lead already has usually costs 50 cents to $1.50.
- A daily spending limit stops Claude for the rest of the day once it's reached. It starts at $2;
  change it in Settings. News shows how much of today's limit you've used.

## Feeds

On the Feeds page you can:

- **Import an OPML file** from your feed reader. Hunt Desk shows the file's folders and lets you
  pick which to add. The first time, every folder is ticked; after that, only folders you've
  imported before. Feeds with "[DO NOT USE]" in their name can come in switched off.
- **Add one feed** by pasting its address or the site's home page.
- Switch feeds on and off, and see when each was last checked and any problem reading it.

Importing again never creates duplicates or brings back folders you left out.

## Leads

- **Write lead** on any article in News, or tick several and **Write a joint lead**.
- **New lead** writes one from a link or text you paste.
- Each lead has tabs for the overview, the hunt process, IOCs, Sigma rules, and XQL queries.
- Claude writes rules and queries from articles on the internet, and an article can hide text
  meant to mislead it. Review every rule and query before you run it. The XQL queries are for
  Palo Alto Networks Cortex XDR, and are marked unvalidated until you've run them there.

### Thorough Sigma rules and XQL queries

The quick way to write rules is one pass by Claude, and it can miss things: two rules that catch
the same events, a field your sensors don't record, or a stage of the attack nobody covered.
When a lead matters, use one of these on its Sigma or XQL tab:

- **Thorough** (the checkbox next to the Write button) maps everything the sources describe, in
  attack order, and writes up to 6 rules or queries for what isn't covered yet. A second, separate
  pass then checks each one against the sources: does the article support it, will it run, how
  noisy will it be, and does it duplicate another? It drops duplicates, fixes what won't run, adds
  rules for real gaps, and lists the blind spots. It takes 3 to 8 minutes.
- **Review these rules** (or queries) runs that second pass on the ones a lead already has. It
  shows each proposed change (fix, remove, or add) with the reason, and nothing changes until you
  choose **Apply these changes**. Applying asks first and names what will be deleted or replaced.

Both leave a **Coverage review** on the tab: what the sources describe and which rule or query
catches each behaviour, the blind spots, and what the review did with each one. It's also in the
export as `coverage-review.md`.

## Exporting

**Export package** on a lead (or on several ticked leads) gives one `.7z` file with the overview,
hunt process, IOCs (as Markdown and CSV), Sigma rules, XQL queries, any coverage review, and
sources. Open it with
7-Zip, Keka, or The Unarchiver.

- An optional password encrypts the files and their names (AES-256). There's no way to open the
  package if the password is lost, and Hunt Desk doesn't keep it.
- Packages carry each article's title and link, never its text. The one exception is text you
  pasted yourself to write a lead.

## Your data

Your data (the database, its backups, and the log) lives in your own account's app-data folder,
readable only by you:

- macOS: `~/Library/Application Support/Hunt Desk`
- Windows: `%LOCALAPPDATA%\Hunt Desk`
- Linux: `~/.local/share/huntdesk`

Set `HUNTDESK_DATA` to keep it somewhere else. If you used an early version that kept its data in
`data/` inside the project folder, Hunt Desk copies it across the first time it starts and then
leaves the old folder alone, so you can delete it once you're happy.

### What leaves your computer

- Requests to the feeds you added, and to an article's page when you write a lead from it.
- What Claude needs, sent to Anthropic: your environment description with each request, plus
  article titles and feed summaries for scoring, or the article's text for writing a lead.
- Nothing else: no analytics, no trackers, and nothing loaded from other websites. The search
  links on the IOCs tab (VirusTotal and others) only open when you click them.

## Backups

Hunt Desk backs up everything once a day while it runs and keeps the newest 14 backups, in the
`backups` folder inside your data folder. **Back up now** in Settings makes one straight away.
Backups sit on the same disk, so your computer's own backup (Time Machine on a Mac) is what
protects them if the disk fails.

### Restoring a backup

Quit Hunt Desk first. Then, in the data folder, put the backup you want in place of the database,
and remove the live database's side files so nothing newer is replayed over it (macOS shown):

```sh
cd ~/Library/Application\ Support/Hunt\ Desk
rm -f huntdesk.sqlite3-wal huntdesk.sqlite3-shm
cp backups/huntdesk-2026-12-08-120000.sqlite3 huntdesk.sqlite3
```

Start Hunt Desk again and everything is as it was when that backup was made.
