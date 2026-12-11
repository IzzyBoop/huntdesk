"""Hunt packages: a lead (or several) as a .7z archive of Markdown, CSV, Sigma, and XQL files.

Everything here is plain data in, bytes out, so it can run off the event loop."""

from __future__ import annotations

import io
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import py7zr

from huntdesk.iocs import TYPE_LABELS, IOCRow, to_csv
from huntdesk.pivots import pivot_links

MIN_PASSWORD = 8
MAX_PASSWORD = 128
MAX_LEADS = 200
STATUS_NAMES = {"new": "New", "hunting": "Hunting", "done": "Done", "dropped": "Dropped"}


@dataclass(frozen=True)
class LeadExport:
    id: int
    title: str
    status: str
    source_url: str
    source_title: str
    created: date
    model_name: str
    body: dict[str, Any] = field(default_factory=dict)
    feed: str = ""
    # Every source the lead was written from: title, url, feed, text_source, note, pasted.
    sources: list[dict[str, str]] = field(default_factory=list)


def slugify(text: str, fallback: str) -> str:
    """A short, ASCII-only file name part: "Hunt: AMOS stealer" -> "hunt-amos-stealer"."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")
    if len(slug) > 60:
        cut = slug[:61]
        # Stop at the last whole word, unless that would leave almost nothing.
        slug = cut.rsplit("-", 1)[0] if cut.rfind("-") >= 20 else cut[:60]
    return slug.strip("-") or fallback


def archive_name(leads: list[LeadExport], today: date) -> str:
    if len(leads) == 1:
        return f"{slugify(leads[0].title, f'lead-{leads[0].id}')}-{today.isoformat()}.7z"
    return f"hunt-leads-{today.isoformat()}.7z"


def folder_names(leads: list[LeadExport]) -> list[str]:
    """One folder per lead, named after its title, never two the same."""
    names: list[str] = []
    for lead in leads:
        name = slugify(lead.title, f"lead-{lead.id}")
        if name in names:
            name = f"{name}-{lead.id}"
        names.append(name)
    return names


def build_package(leads: list[LeadExport], password: str = "") -> bytes:
    """The .7z bytes. With a password, the files and their names are encrypted (AES-256)."""
    buffer = io.BytesIO()
    with py7zr.SevenZipFile(
        buffer, "w", password=password or None, header_encryption=bool(password)
    ) as archive:
        for folder, lead in zip(folder_names(leads), leads, strict=True):
            for path, text in lead_files(lead).items():
                archive.writestr(text.encode(), f"{folder}/{path}")
    return buffer.getvalue()


def lead_files(lead: LeadExport) -> dict[str, str]:
    """Every file in one lead's folder, by relative path."""
    draft = lead.body.get("draft") or {}
    iocs = [IOCRow(**i) for i in lead.body.get("iocs", [])]
    sigma_names = _numbered(draft.get("sigma_rules", []), "sigma", "yml")
    xql_names = _numbered(draft.get("xql_queries", []), "xql", "xql")
    files = {
        "README.md": _readme(lead, draft, iocs, sigma_names, xql_names),
        "hunt-process.md": _hunt_process(lead, draft),
        "iocs.md": _iocs_md(lead, iocs),
        "iocs.csv": to_csv(iocs),
        "sources.md": _sources(lead),
    }
    if lead.body.get("reviews"):
        files["coverage-review.md"] = _coverage(lead)
    for name, rule in zip(sigma_names, draft.get("sigma_rules", []), strict=True):
        files[name] = _ending_newline(rule.get("yaml", ""))
    for name, query in zip(xql_names, draft.get("xql_queries", []), strict=True):
        files[name] = _ending_newline(query.get("query", ""))
    return files


# ---- Markdown helpers ----------------------------------------------------------------------


def _numbered(items: list[dict[str, Any]], folder: str, ext: str) -> list[str]:
    width = max(2, len(str(len(items))))
    return [
        f"{folder}/{n:0{width}d}-{slugify(item.get('title', ''), folder)}.{ext}"
        for n, item in enumerate(items, 1)
    ]


def _ending_newline(text: str) -> str:
    text = text.strip("\n")
    return f"{text}\n" if text else ""


def _line(text: str) -> str:
    """Model text on one line, so it can't break a list item or heading."""
    return " ".join(str(text).split())


def _cell(text: str) -> str:
    return _line(text).replace("|", "\\|")


def _link_text(text: str) -> str:
    return _line(text).replace("[", "\\[").replace("]", "\\]")


def _link(text: str, url: str) -> str:
    return f"[{_link_text(text)}](<{url.replace('>', '%3E')}>)"


def _fence(text: str, info: str = "") -> str:
    """A code fence longer than any run of backticks inside the text."""
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}{info}\n{text.strip(chr(10))}\n{ticks}"


def _bullets(items: list[str]) -> str:
    return "\n".join(f"- {_line(i)}" for i in items) if items else "- None listed."


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _day(value: date) -> str:
    return f"{value:%b} {value.day}, {value.year}"


def _source_line(lead: LeadExport) -> str:
    if len(lead.sources) > 1:
        return f"{len(lead.sources)} articles (see `sources.md`)"
    if lead.source_url:
        return _link(lead.source_title or lead.source_url, lead.source_url)
    return f"Text you pasted: “{_line(lead.source_title)}”"


def _one_source(source: dict[str, str]) -> str:
    title = source.get("title", "") or source.get("url", "")
    if source.get("url"):
        return _link(title, source["url"])
    return f"Text you pasted: “{_line(title)}”"


def _how(text_source: str, note: str, what: str = "page") -> str:
    if text_source == "page":
        return f"Written from the full {what}."
    if text_source == "summary":
        clean = _line(note).rstrip(".")
        how = f"Written from the feed's short summary only, because the {what} couldn't be read"
        return how + (f" ({clean.lower()})." if clean else ".")
    return "Written from text you pasted (below)."


# ---- Files ---------------------------------------------------------------------------------


def _readme(
    lead: LeadExport,
    draft: dict[str, Any],
    iocs: list[IOCRow],
    sigma_names: list[str],
    xql_names: list[str],
) -> str:
    techniques = [
        f"{t.get('id', '')} {t.get('name', '')}: {t.get('how', '')}"
        for t in draft.get("techniques", [])
    ]
    confidence = str(draft.get("confidence", "")).capitalize()
    suggested = sum(1 for i in iocs if not i.in_article)
    checks = lead.body.get("sigma", [])
    lints = lead.body.get("xql", [])

    sigma_lines = []
    for n, (name, rule) in enumerate(zip(sigma_names, draft.get("sigma_rules", []), strict=True)):
        check: dict[str, Any] = (
            checks[n] if n < len(checks) else {"ok": False, "problems": ["Not checked."]}
        )
        verdict = (
            "passes pySigma checks"
            if check.get("ok")
            else "pySigma found problems: " + "; ".join(_line(p) for p in check.get("problems", []))
        )
        sigma_lines.append(f"- `{name}`: {_line(rule.get('title', ''))} ({verdict})")
    xql_lines = []
    for n, (name, query) in enumerate(zip(xql_names, draft.get("xql_queries", []), strict=True)):
        lint: dict[str, Any] = lints[n] if n < len(lints) else {}
        notes = [_line(p) for p in lint.get("problems", [])]
        if lint.get("unknown_fields"):
            notes.append("check these fields exist: " + ", ".join(lint["unknown_fields"]))
        note = f" ({'; '.join(notes)})" if notes else ""
        xql_lines.append(f"- `{name}`: {_line(query.get('title', ''))}{note}")

    parts = [
        f"# {_line(lead.title)}",
        _line(draft.get("summary", "")),
        "\n".join(
            [
                f"- Status: {STATUS_NAMES.get(lead.status, lead.status)}",
                f"- Confidence: {confidence}. {_line(draft.get('confidence_why', ''))}".rstrip(),
                f"- Source: {_source_line(lead)}",
                f"- Drafted by {lead.model_name} with Hunt Desk on {_day(lead.created)}. "
                "Review everything before you act on it.",
            ]
        ),
        "## Hypothesis",
        _line(draft.get("hypothesis", "")),
        "## Platforms and names",
        "\n".join(
            [
                f"- Platforms: {', '.join(draft.get('platforms', [])) or 'None listed'}",
                f"- Names: {', '.join(_line(n) for n in draft.get('names', [])) or 'None listed'}",
            ]
        ),
        "## ATT&CK techniques",
        _bullets(techniques),
        "## Telemetry you'll need",
        _bullets(draft.get("telemetry", [])),
        "## False positives to expect",
        _bullets(draft.get("false_positives", [])),
        "## What's in this folder",
        "\n".join(
            [
                "- `hunt-process.md`: the hunt steps, pivots, and tools.",
                f"- `iocs.md` and `iocs.csv`: {_plural(len(iocs), 'indicator', 'indicators')}"
                + (f", {suggested} of them suggested by Claude" if suggested else "")
                + ". The CSV has the raw values for your tools.",
                "- `sources.md`: where this lead came from.",
            ]
            + (
                [
                    "- `coverage-review.md`: what the sources describe, what the rules and "
                    "queries cover, and the blind spots, from Hunt Desk's thorough review."
                ]
                if lead.body.get("reviews")
                else []
            )
        ),
        "## Review before you run anything",
        "Claude wrote the Sigma rules and XQL queries below from articles on the internet. An "
        "article can hide text meant to mislead it, so a rule or query can look right and still "
        "miss the activity. Read each one before it goes into your SIEM or EDR.",
        "### Sigma rules",
        "pySigma checks that each rule is well formed, not that it catches the right thing."
        if sigma_lines
        else "",
        "\n".join(sigma_lines) or "- None.",
        "### XQL queries",
        "These are XQL queries for Palo Alto Networks Cortex XDR, and they're unvalidated: run "
        "each one in Cortex before trusting a result, especially a zero-row one.",
        "\n".join(xql_lines) or "- None.",
    ]
    return "\n\n".join(p for p in parts if p) + "\n"


_REVIEW_ACTIONS = {
    "added": "Added",
    "fixed": "Fixed, then added",
    "dropped": "Dropped",
    "gap": "Added to close a gap",
    "kept": "Kept",
    "fix": "Fix proposed",
    "remove": "Removal proposed",
}


def _coverage(lead: LeadExport) -> str:
    """The coverage reviews from thorough mode, one section each for Sigma and XQL."""
    parts = [
        f"# Coverage review: {_line(lead.title)}",
        "Claude reviewed these against the sources. A review describes the rules or queries as "
        "they were when it ran, so later changes aren't reflected here.",
    ]
    for which, heading in (("sigma", "Sigma rules"), ("xql", "XQL queries")):
        review = lead.body.get("reviews", {}).get(which)
        if not review:
            continue
        coverage = [
            f"{c.get('behaviour', '')}: "
            + (", ".join(c.get("covered_by", [])) or "**not covered**")
            for c in review.get("coverage", [])
        ]
        changes = [
            f"{_REVIEW_ACTIONS.get(c.get('action', ''), c.get('action', ''))}: {c.get('title', '')}"
            + (f". {c['why']}" if c.get("why") else "")
            for c in review.get("changes", [])
        ]
        parts += [
            f"## {heading}",
            _line(review.get("note", "")),
            _line(review.get("summary", "")),
            "### What the sources describe, and what detects it",
            _bullets(coverage),
            "### Blind spots",
            _bullets(review.get("blind_spots", [])),
            "### What the review did",
            _bullets(changes),
        ]
    return "\n\n".join(p for p in parts if p) + "\n"


def _hunt_process(lead: LeadExport, draft: dict[str, Any]) -> str:
    steps = []
    for n, step in enumerate(draft.get("hunt_steps", []), 1):
        steps.append(f"### {n}. {_line(step.get('title', ''))}\n\n{step.get('detail', '').strip()}")
    tools = [f"**{_line(t.get('name', ''))}**: {t.get('use', '')}" for t in draft.get("tools", [])]
    parts = [
        f"# Hunt process: {_line(lead.title)}",
        "## Hypothesis",
        _line(draft.get("hypothesis", "")),
        "## Steps",
        "\n\n".join(steps) or "No steps listed.",
        "## Pivots",
        _bullets(draft.get("pivots", [])),
        "## Tools",
        "\n".join(f"- {_line(t)}" for t in tools) or "- None listed.",
    ]
    return "\n\n".join(parts) + "\n"


def _iocs_md(lead: LeadExport, iocs: list[IOCRow]) -> str:
    head = [
        f"# Indicators: {_line(lead.title)}",
        "Defanged so they can't be opened by accident. `iocs.csv` has the raw values. "
        "“Claude” in the Source column means Claude suggested it and it isn't in the source text, "
        "so check it before you rely on it. The look-up links open the indicator on that site, "
        "so only use them when that's OK for your hunt.",
    ]
    if not iocs:
        return "\n\n".join([*head, "No indicators were found for this lead."]) + "\n"
    rows = [
        "| Type | Indicator | Source | Context | Look up |",
        "| --- | --- | --- | --- | --- |",
    ]
    for i in iocs:
        links = " · ".join(_link(p.site, p.url) for p in pivot_links(i.type, i.value))
        rows.append(
            f"| {TYPE_LABELS.get(i.type, i.type)} | `{_cell(i.defanged).replace('`', '')}` | "
            f"{'Article' if i.in_article else 'Claude'} | {_cell(i.context)} | {links or '—'} |"
        )
    return "\n\n".join([*head, "\n".join(rows)]) + "\n"


def _sources(lead: LeadExport) -> str:
    sources = lead.sources or [
        {
            "title": lead.source_title,
            "url": lead.source_url,
            "feed": lead.feed,
            "text_source": lead.body.get("text_source", ""),
            "note": lead.body.get("text_note", ""),
            "pasted": lead.body.get("source_text", ""),
        }
    ]
    parts = ["# Sources"]
    for n, source in enumerate(sources, start=1):
        lines = [f"- {_one_source(source)}"]
        if source.get("feed"):
            lines.append(f"- From the feed “{_line(source['feed'])}”.")
        lines.append(f"- {_how(source.get('text_source', ''), source.get('note', ''))}")
        section = "\n".join(lines)
        if len(sources) > 1:
            section = f"## Source {n}\n\n{section}"
        parts.append(section)
        if source.get("pasted"):
            heading = "The text you pasted" if len(sources) == 1 else f"Text pasted for source {n}"
            parts += [
                f"{'##' if len(sources) == 1 else '###'} {heading}",
                _fence(source["pasted"], "text"),
            ]
    parts.append(f"Lead started {_day(lead.created)}.")
    return "\n\n".join(parts) + "\n"
