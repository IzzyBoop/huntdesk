# Changelog

## 2026.12.12-1

- The browser tab icon matches the new look: the magnifier from the top bar, in orange on black.
- Removed Herobrine.

## 2026.12.12

- A new look. Hunt Desk now has one design in light and dark: black paper and bone ink, or the
  reverse, with a faint wall of detection queries behind the page. Its buttons, cards, tables,
  and menus are the same ones the rest of the design uses, and its fonts ship inside Hunt Desk.
- Light, dark, or the same as your computer is now a three-way switch in the top bar, and the
  same switch sits in Settings → Appearance. If you'd picked light or dark before, it carries
  over.
- The ten colour themes (Catppuccin, Nord, and the rest) and the turning globe are gone, to
  keep one look that's checked for contrast in both modes.
- Removed Herobrine.

## 2026.12.11

- New **Thorough** checkbox next to "Write Sigma rules" and "Write XQL queries", for when a lead
  matters. The quick way writes rules in one pass, and that pass could leave two rules catching
  the same thing, use fields your sensors don't record, or skip whole stages of an attack.
  Thorough mode maps everything the sources describe, writes rules for what isn't covered, then
  has a second pass check each one against the sources. It drops duplicates, fixes rules that
  won't run, closes real gaps, and lists the blind spots. It usually costs 75 cents to $2 and
  takes a few minutes. The quick way is unchanged and still the default.
- New **Review these rules** (and **Review these queries**) button for the rules a lead already
  has. It proposes fixes, removals, and additions with a reason for each, and changes nothing
  until you apply them. Applying asks first and names what will be deleted or replaced.
- Both leave a **Coverage review** on the Sigma or XQL tab, showing what the sources describe,
  which rule catches each behaviour, and the blind spots. Exports include it as
  `coverage-review.md`.
- Removed Herobrine.

## 2026.12.10

First version: a news reader for your security blogs.

- Import your feed list from an OPML file and pick which of its folders to add (feeds outside
  any folder too). Feeds with "[DO NOT USE]" in their name can come in switched off, and
  importing again never creates duplicates or brings back folders you left out.
- The News page lists new posts from the last 30 days, newest first, with search, a feed filter,
  paging, and bulk dismiss that you can undo.
- Each feed adds at most 30 posts per check, so a very busy feed can't bury the rest.
- Feeds that only date their newest posts no longer flood the list with old ones on the first check.
- When a feed can't be read, the Feeds page says why in plain words (for example, that its
  address now goes to another company's website).
- Claude now scores every new article for hunt value (0 to 10), with a one-line reason and tags for
  platforms, malware or actor names, and ATT&CK techniques. Scoring uses Claude Haiku and costs a
  fraction of a cent per article.
- Sort the news by best hunt leads, and filter by hunt value, platform, feed, or "only
  huntable".
- New Settings page: describe your environment so scores fit what you defend, set how often feeds
  are checked, and set a daily Claude spending limit. It also shows today's estimated spend.
- Write a hunt lead from any article with **Write lead**. Claude Opus reads the full article
  (or the feed's summary if the page can't be read) and writes a hypothesis, hunt steps, pivots,
  tools, and IOCs. Leads are only ever written when you ask, and a lead usually costs 20 to 50
  cents.
- IOCs are pulled from the article without AI and shown defanged, with copy buttons, a CSV
  download, and search links for VirusTotal, urlscan, MalwareBazaar, ThreatFox, crt.sh, and
  Shodan. Anything Claude suggests that isn't in the article is clearly marked.
- Sigma rules are checked with pySigma. A rule that fails gets one automatic fix from Claude,
  and any problems left are listed next to it.
- XQL queries are checked for broken structure and for fields Hunt Desk doesn't recognise, and
  are always marked unvalidated until you've run them in Cortex.
- New Leads page with search, status (New, Hunting, Done, Dropped), paging, bulk status changes,
  and bulk delete with a confirmation.
- New lead page: write a lead from a link, or paste the text of a report that's behind a login or
  in a PDF. Links to this computer or your local network are refused, and writing a lead from
  the same link or text again opens the lead you already have.
- Turn any Sigma rule into a matching XQL query, or any XQL query into a matching Sigma rule,
  with one button. The two are linked to each other on the lead page, so you can jump between
  them.
- Sigma rules and XQL queries are written only when you ask, with **Write Sigma rules** and
  **Write XQL queries** on the lead's tabs, so a new lead is quicker and cheaper. Ask again for
  up to 2 more covering behaviour the existing ones miss. New rules get the same pySigma checks
  and one fix.
- Paste specific activity (indicators, command lines, file paths, or log lines) on the Sigma or
  XQL tab, and Claude writes one rule or query that matches exactly that. The rule shows what you
  pasted, folded away under it.
- Export a lead as a hunt package: one .7z file with an overview, the hunt process, IOCs (as
  Markdown and CSV), Sigma rules, XQL queries, and sources. Select several leads on the Leads
  page to get one package with a folder for each. Add a password if you like, and the files and
  their names are encrypted.
- The Leads page has charts of your leads by hunt value, platform, and confidence. Pick a bar to
  show only those leads, and pick it again (or remove its tag above the charts) to show all. Sort
  the list by hunt value from the chart or the Sort menu. Fold the charts away and they stay
  folded.
- The News page has the same kind of charts, for hunt value and platform.
- Charts side by side are now the same height, and their bars start level, even when one chart
  has more bars or a longer note than the others.
- Both pages have a From and To date-and-time picker: on News it filters by when the article was
  published, and on Leads by when the lead was written. Pick any dates and times you like, or use
  the quick links (last 24 hours, 3 days, 7 days, or 30 days). The range shows as a tag you can
  remove, and the charts count only what's in it.
- The filters on both pages are tidier: search, dates, and Apply on one line, with the smaller
  choices on the line below. On News, "Show dismissed" is now a link beside the article count,
  and the page size sits under the page links.
- "1 article match your filters" now reads "1 article matches your filters" (and the same on Leads).
- Hunt Desk now backs up everything (news, scores, leads, and settings) once a day while it runs,
  and keeps the newest 14 copies. Settings shows when the last one was made and has a
  **Back up now** button. The README says how to restore one.
- Fixed: the "Writing this lead" page could sit there forever even after the lead was done. It
  checks for progress every couple of seconds, and if one of those checks never got an answer,
  it stopped checking. Now each check gives up after 8 seconds and tries again, and if Hunt Desk
  hasn't answered for 30 seconds the page says so and offers a reload link.
- An XQL query that passes every check now says "Passes shape checks" instead of "Unvalidated",
  so you can tell it apart from one with unknown fields. The note above the queries still says
  to run each one in Cortex before trusting it.
- The lead header now reads "Written 3 days ago by Claude Opus 5.5" instead of "Started 3 days
  ago".
- Buttons now use the words on screen as their name for screen readers and voice control (for
  example, "Write lead" and "Theme: dark"), so saying what you see works.
- A mistyped address now shows a "That page isn't here" page with a way back, instead of a bare
  error.
- New Settings → Appearance: pick a colour theme (Hunt Desk's own, or Catppuccin, Rosé Pine,
  Nord, Gruvbox, Tokyo Night, Kanagawa, Everforest, Dracula, Solarized, or Plain), its dark
  version, and light, dark, or follow your computer. A few theme colours are a shade stronger
  than in the original palettes, so grey text and links stay easy to read.
- New Ink look: black paper and bone ink (or the reverse in light mode), serif page titles, small
  spaced capitals, square corners, and one burnt-orange signal colour, over graph paper. On wide
  windows a globe with real country outlines turns slowly in the corner, with arcs running
  between countries like attack paths. The arcs are random, leaning towards countries that come
  up often in threat reporting, and don't show real activity. The globe holds still if your
  computer is set to reduce motion, and pauses while the tab is hidden. Map outlines are from
  Natural Earth (public domain).
- **Save settings** now sits in a bar pinned to the bottom of the window, so it's always in
  reach and no longer lands in the middle of the page above Appearance and Backups (which
  apply on their own).
- Add a single feed by pasting its address on the Feeds page. A website's home page works too,
  if the site says where its feed is. A feed you already have is never added twice, and new feeds
  go in an "Added by hand" folder and start fetching straight away.
- The Feeds page now says "1 feed" rather than "1 feeds".
- On a lead page, long ATT&CK technique names and descriptions ran past the edge of their box.
  A rule meant to keep the Feeds table's numbers on one line was stopping every table from
  wrapping. It now applies only to the Feeds table.
- The Hunt Desk name in the top corner no longer goes to News (the tabs do that). Try clicking it.
- Write one lead from several articles: tick 2 to 6 of them on the News page and choose
  **Write a joint lead**. Picking the same articles again opens the lead you already have.
- Add more articles to a lead after it's written, and Claude updates it with what they add. Add
  them from the lead's page (pick from your news, or paste a link or text), or tick them on the
  News page and choose **Add to a lead**. Your status, your indicator changes, and any Sigma
  rules or XQL queries are kept. A lead can have up to 8 sources, and the Overview lists them.
- **Regenerate lead** on a lead's Overview has Claude write the whole lead again from scratch,
  from all its sources. You see what it will cost and what goes before it starts. The lead you
  have stays until the new one is ready. Its Sigma rules and XQL queries are deleted, so you can
  ask for fresh ones that match the new lead. Your status and your own indicator changes are kept.
- Add, edit, and delete IOCs by hand on the IOCs tab. Hunt Desk works out the type for you (or
  pick one), refuses duplicates, and asks before deleting. Indicators you delete stay deleted
  when the lead is updated with a new article.
- Fixed: a lead about an IIS bug listed asp.net and vb.net as domains. The article said
  "ASP.NET" and "VB.NET", and because .net is a real domain ending, Hunt Desk took them for
  domains. Product and code names like these (and System.IO, Socket.IO, or anything written with
  a capitalised ending such as Contoso.NET) are no longer treated as domains unless the article
  defangs them or also writes them in lower case. Existing leads were cleaned up once.
- Lead statuses each have their own colour and icon: New is amber with a dot, Hunting is blue
  with a crosshair, Done is green with a tick, and Dropped is grey with a cross.
- On News, the hunt value chip has a small three-bar meter (one bar for Low, two for Medium,
  three for High) in grey, amber, or red. Tags are coloured by kind: blue for platforms, berry
  for malware and actor names, and green with a tick for Huntable. A key above the list says
  which is which. The colours were checked for colour-blind readers, and every chip still has
  its word, so colour is never the only clue.
- Fixed: on Leads and News, a card with a short title and little text had its status or score
  chip partway across instead of at the right edge. The card's text area only took the width
  its words needed. It now fills the card.
- The Ink look's graph paper is now a faint wall of hunt code: an XQL query, a Sigma rule, a YARA
  rule, a hex dump, a process tree, and a few made-up indicators, with the odd value picked out in
  the signal colour. It fades away behind the reading column so text stays easy to read, it
  doesn't move, and the globe is unchanged.
- Your data now lives in your account's app-data folder (on a Mac, `~/Library/Application
  Support/Hunt Desk`) instead of inside the project folder. The first start copies your old
  `data/` folder across, checks the copy, and leaves the original alone. If the copy fails,
  Hunt Desk doesn't start and tells you where your data still is.
- Paste your own Claude API key in Settings. Hunt Desk checks it with Anthropic before saving,
  keeps it in your computer's password store (the Keychain on a Mac) rather than its own files,
  and only ever shows its last four characters. There are buttons to test it and to remove it,
  and changes take effect straight away, without a restart.
- News now says what writing a lead costs (usually 20 to 50 cents) and how much of today's Claude
  limit you've used, with a link to change it. A new install starts with a $2 daily limit instead
  of $5; a limit you've already set stays as it is.
- A fresh install opens News on a "Get started" checklist: add your Claude API key, add the
  feeds you read, and describe what you defend. Each step ticks itself off, the list goes away
  when all three are done, and you can hide it once Claude and your feeds are set up.
- The Sigma and XQL tabs, and exported packages, now say to review rules and queries before you
  run them: Claude writes them from articles on the internet, and an article can hide text meant
  to mislead it. Each tab lists the articles it was written from, and the XQL tab says plainly
  that the queries are for Palo Alto Networks Cortex XDR.
- The Export page and the README now say that a hunt package carries each article's title and
  link, never its text, apart from text you pasted yourself to write a lead.
- Hunt Desk now turns away any change sent to it that doesn't come from its own pages, even
  when the browser doesn't say where it came from. Before, such a request was let through. You
  won't notice anything; it just closes a gap another website could have used.
- Hunt Desk can now be installed straight from GitHub with `uv tool install` or `pipx install`,
  and started with the `huntdesk` command. Before, an install like that would have left out
  Claude's instructions, so scoring and lead writing would have failed; they now ship inside
  the app. Tested on Python 3.12, 3.13, and 3.14.
- Hunt Desk is now released under the MIT License. The README is a short overview, with the
  details in a new guide (`docs/GUIDE.md`), and there's a security policy, a guide for
  contributors, and credits for the colour themes and map.
- Starting Hunt Desk no longer prints a warning about "SOCKS support". It came from a part of a
  library that Hunt Desk never uses.
- Settings now points to the guide for restoring a backup, and its note about where backups are
  kept reads the same on every computer, not only a Mac.
- The README now shows Hunt Desk in light, dark, and Ink, and has a short privacy section.
- Fixed text on a lead stopping mid-word, such as a confidence reason ending "…so the h". When
  Claude wrote more than a field allows, Hunt Desk cut it at an exact length. It now ends on a
  whole word with "…". Indicators are never shortened this way, so they stay exact.
- Removed Herobrine.
