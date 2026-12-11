"""Thorough mode for Sigma rules and XQL queries: the pieces that don't call Claude.

A thorough write maps the sources' behaviour and drafts rules (one Claude call), checks them,
then has a second, separate call review them for faithfulness, whether they'll run, noise,
duplicates, and gaps. A review of a lead's existing rules runs only the second call and
proposes changes, which the hunter applies or discards.

Everything here works on the lead body's plain JSON, so it is easy to test.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

import yaml

from huntdesk.ai.client import DetectionKind, _short, review_item
from huntdesk.ai.schemas import DetectionReview, SigmaDraft, ThoroughDraft, XqlDraft

THOROUGH_MOST_NEW = 6  # the most items one thorough write adds

LIST_KEY: dict[str, str] = {"sigma": "sigma_rules", "xql": "xql_queries"}
TEXT_KEY: dict[str, str] = {"sigma": "yaml", "xql": "query"}

Draft = SigmaDraft | XqlDraft


def noun(which: str, count: int) -> str:
    if which == "sigma":
        return "Sigma rule" if count == 1 else "Sigma rules"
    return "XQL query" if count == 1 else "XQL queries"


def counted(which: str, count: int) -> str:
    return f"{count} {noun(which, count)}"


def text_of(draft: Draft) -> str:
    return draft.yaml if isinstance(draft, SigmaDraft) else draft.query


def title_from(which: str, text: str, fallback: str) -> str:
    """A fixed Sigma rule's own title, so the list matches the rule. XQL has no title field."""
    if which != "sigma":
        return fallback
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return fallback
    title = data.get("title") if isinstance(data, dict) else None
    return _short(title, 120) if isinstance(title, str) and title.strip() else fallback


def with_text(draft: Draft, text: str) -> Draft:
    """The draft with a fixed text, retitled from it when it's a Sigma rule."""
    if isinstance(draft, SigmaDraft):
        return draft.model_copy(
            update={"yaml": text, "title": title_from("sigma", text, draft.title)}
        )
    return draft.model_copy(update={"query": text})


def check_summary(which: str, check: dict[str, Any] | None) -> str:
    """What Hunt Desk's own checks said, in a line the reviewer can read."""
    if check is None:
        return "not checked"
    if which == "sigma":
        if check.get("ok"):
            return "passes pySigma checks"
        return "pySigma found problems: " + "; ".join(check.get("problems", []))
    notes = list(check.get("problems", []))
    if check.get("unknown_fields"):
        notes.append(
            "fields not in Hunt Desk's list of common xdr_data fields: "
            + ", ".join(check["unknown_fields"])
        )
    return "; ".join(notes) or "passes shape checks (it hasn't been run in Cortex)"


def fingerprint(items: list[dict[str, Any]], which: str) -> str:
    """Identifies a set of rules or queries, so a proposal isn't applied to a set that has
    changed since it was reviewed."""
    texts = [i.get(TEXT_KEY[which], "") for i in items]
    return hashlib.sha256(json.dumps(texts).encode()).hexdigest()[:16]


def existing_text(items: list[dict[str, Any]], which: str) -> str:
    """The lead's current rules or queries, for the drafter."""
    parts = [
        f"{noun(which, 1)} {n}: {item.get('title', '')}\n{item.get(TEXT_KEY[which], '')}"
        for n, item in enumerate(items, start=1)
    ]
    return "\n\n".join(parts) or "(none yet)"


def review_items(
    which: str,
    existing: list[dict[str, Any]],
    existing_checks: list[dict[str, Any]],
    new: list[Draft] = (),  # type: ignore[assignment]
    new_checks: list[dict[str, Any]] = (),  # type: ignore[assignment]
) -> str:
    """Every item the reviewer sees: E1… are on the lead, N1… were just drafted."""
    blocks = [
        review_item(
            f"E{n}",
            item.get("title", ""),
            check_summary(which, existing_checks[n - 1] if n - 1 < len(existing_checks) else None),
            item.get(TEXT_KEY[which], ""),
        )
        for n, item in enumerate(existing, start=1)
    ]
    blocks += [
        review_item(f"N{n}", draft.title, check_summary(which, check), text_of(draft))
        for n, (draft, check) in enumerate(zip(new, new_checks, strict=True), start=1)
    ]
    return "\n".join(blocks)


def plan_text(plan: ThoroughDraft) -> str:
    """The drafter's behaviour map and blind spots, for the reviewer."""
    lines = ["Behaviour the drafter found in the sources:"]
    for b in plan.behaviours:
        covered = ", ".join(b.covered_by) or "nothing yet"
        lines.append(
            f"- [{b.stage}] {b.behaviour} Evidence: {b.evidence} Telemetry: {b.telemetry} "
            f"Already covered by: {covered}."
        )
    if plan.blind_spots:
        lines.append("Blind spots the drafter found:")
        lines += [f"- {b}" for b in plan.blind_spots]
    return "\n".join(lines)


def new_from_review(review: DetectionReview, which: DetectionKind) -> list[Draft]:
    return list(review.new_sigma_rules if which == "sigma" else review.new_xql_queries)


@dataclass
class Outcome:
    """What a review of freshly drafted items comes to."""

    kept: list[Draft] = field(default_factory=list)
    changes: list[dict[str, str]] = field(default_factory=list)


def settle_new(
    drafts: list[Draft], review: DetectionReview, which: DetectionKind, room: int
) -> Outcome:
    """Apply the reviewer's verdicts on just-drafted items (N1…), then add its gap items,
    keeping within `room`."""
    verdicts = {v.ref: v for v in review.verdicts}
    out = Outcome()
    for n, draft in enumerate(drafts, start=1):
        verdict = verdicts.get(f"N{n}")
        if verdict is None:
            out.kept.append(draft)
            out.changes.append(
                {"title": draft.title, "action": "added", "why": "The review didn't mention it."}
            )
        elif verdict.action == "drop":
            out.changes.append({"title": draft.title, "action": "dropped", "why": verdict.why})
        elif verdict.action == "fix" and verdict.fixed.strip():
            out.kept.append(with_text(draft, verdict.fixed))
            out.changes.append({"title": draft.title, "action": "fixed", "why": verdict.why})
        else:
            out.kept.append(draft)
            out.changes.append({"title": draft.title, "action": "added", "why": verdict.why})
    for gap in new_from_review(review, which):
        if len(out.kept) >= room:
            break
        out.kept.append(gap)
        out.changes.append({"title": gap.title, "action": "gap", "why": gap.purpose})
    out.kept = out.kept[:room]
    return out


def panel(
    mode: str,
    review: DetectionReview | None,
    changes: list[dict[str, str]],
    *,
    at: str,
    plan: ThoroughDraft | None = None,
    note: str = "",
) -> dict[str, Any]:
    """The coverage review shown on the Sigma or XQL tab, and saved in exports."""
    if review is not None:
        coverage = [c.model_dump() for c in review.coverage]
        blind_spots = list(review.blind_spots)
        summary = review.summary
    else:
        coverage = [
            {"behaviour": b.behaviour, "covered_by": b.covered_by}
            for b in (plan.behaviours if plan else [])
        ]
        blind_spots = list(plan.blind_spots) if plan else []
        summary = ""
    return {
        "mode": mode,
        "at": at,
        "summary": summary,
        "coverage": coverage,
        "blind_spots": blind_spots,
        "changes": changes,
        "note": note,
    }


def proposal_from(
    existing: list[dict[str, Any]], review: DetectionReview, which: str
) -> dict[str, Any]:
    """What the review of existing items proposes: an action for each, plus gap items. Item
    texts and checks for fixes and additions are filled in by the caller once checked."""
    verdicts = {v.ref: v for v in review.verdicts}
    items = []
    for n, item in enumerate(existing, start=1):
        verdict = verdicts.get(f"E{n}")
        action = verdict.action if verdict else "keep"
        if action == "fix" and not (verdict and verdict.fixed.strip()):
            action = "keep"
        items.append(
            {
                "index": n - 1,
                "title": item.get("title", ""),
                "action": action,
                "why": verdict.why if verdict else "The review didn't mention it.",
                "text": verdict.fixed if verdict and action == "fix" else "",
            }
        )
    return {"fingerprint": fingerprint(existing, which), "items": items, "new": []}


def proposal_changes(proposal: dict[str, Any]) -> list[dict[str, str]]:
    """The proposal as the panel's list of changes."""
    names = {"keep": "kept", "fix": "fix", "drop": "remove"}
    changes = [
        {"title": i["title"], "action": names[i["action"]], "why": i["why"]}
        for i in proposal["items"]
    ]
    changes += [
        {"title": n["title"], "action": "gap", "why": n["purpose"]} for n in proposal["new"]
    ]
    return changes


def has_changes(proposal: dict[str, Any]) -> bool:
    return bool(proposal["new"]) or any(i["action"] != "keep" for i in proposal["items"])


def proposal_counts(proposal: dict[str, Any]) -> dict[str, int]:
    actions = [i["action"] for i in proposal["items"]]
    return {
        "fix": actions.count("fix"),
        "drop": actions.count("drop"),
        "new": len(proposal["new"]),
    }


class StaleProposal(Exception):
    pass


def apply_proposal(body: dict[str, Any], which: str, most: int) -> dict[str, int]:
    """Apply a pending proposal to the lead body in place, and return what changed. Keeps the
    links between Sigma rules and XQL queries that translate each other pointing at the right
    items. Raises StaleProposal if the items changed since the review."""
    proposal = body.get("proposals", {}).get(which)
    if not proposal:
        raise StaleProposal("There are no proposed changes to apply.")
    draft = body["draft"]
    items: list[dict[str, Any]] = draft.get(LIST_KEY[which], [])
    checks: list[dict[str, Any]] = body.get(which, [])
    if fingerprint(items, which) != proposal["fingerprint"] or len(proposal["items"]) != len(items):
        del body["proposals"][which]
        raise StaleProposal(
            f"The {noun(which, 2)} changed after the review, so its proposals no longer fit. "
            "Run the review again."
        )
    kept_items: list[dict[str, Any]] = []
    kept_checks: list[dict[str, Any]] = []
    moved: dict[int, int] = {}
    for change in proposal["items"]:
        index = change["index"]
        if change["action"] == "drop":
            continue
        item = dict(items[index])
        check = checks[index] if index < len(checks) else {}
        if change["action"] == "fix":
            item[TEXT_KEY[which]] = change["text"]
            item["title"] = title_from(which, change["text"], item.get("title", ""))
            check = change["check"]
        moved[index] = len(kept_items)
        kept_items.append(item)
        kept_checks.append(check)
    for new in proposal["new"][: max(0, most - len(kept_items))]:
        kept_items.append(
            {"title": new["title"], "purpose": new["purpose"], TEXT_KEY[which]: new["text"]}
        )
        kept_checks.append(new["check"])

    # Translations in the other list point at items here by position.
    other = "xql" if which == "sigma" else "sigma"
    for item in draft.get(LIST_KEY[other], []):
        origin = item.get("based_on")
        if origin and origin.get("kind") == which:
            if origin["index"] in moved:
                origin["index"] = moved[origin["index"]]
            else:
                del item["based_on"]

    counts = proposal_counts(proposal)
    counts["new"] = len(kept_items) - (len(items) - counts["drop"])
    draft[LIST_KEY[which]] = kept_items
    body[which] = kept_checks
    del body["proposals"][which]
    review = body.get("reviews", {}).get(which)
    if review is not None:
        review["applied"] = True
    return counts


def _join(phrases: list[str]) -> str:
    if len(phrases) <= 2:
        return " and ".join(phrases)
    return ", ".join(phrases[:-1]) + ", and " + phrases[-1]


def applied_message(which: str, counts: dict[str, int]) -> str:
    """Like "Applied the review: 2 Sigma rules removed, 1 fixed, and 1 added."."""
    steps = [(counts["drop"], "removed"), (counts["fix"], "fixed"), (counts["new"], "added")]
    phrases = [
        (f"{counted(which, n)} {verb}" if not done else f"{n} {verb}")
        for done, (n, verb) in enumerate((n, v) for n, v in steps if n)
    ]
    if not phrases:
        return "Applied the review. Nothing needed changing."
    return f"Applied the review: {_join(phrases)}."
