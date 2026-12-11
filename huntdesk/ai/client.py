"""The one place Hunt Desk talks to Claude. Everything else goes through the `AIClient` protocol,
so tests can swap in `FakeAI` and never call the real API."""

from __future__ import annotations

import asyncio
import contextlib
import html
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Literal, Protocol

import anthropic

from huntdesk.ai.pricing import LEAD_MODEL, TRIAGE_MODEL, Usage
from huntdesk.ai.schemas import (
    Behaviour,
    CoverageLine,
    DetectionReview,
    ExtraDetections,
    HuntStep,
    ItemVerdict,
    LeadDraft,
    LeadIOC,
    LeadTechnique,
    LeadTool,
    SigmaDraft,
    SigmaFix,
    ThoroughDraft,
    TriageBatch,
    TriageItem,
    XqlDraft,
)
from huntdesk.iocs import extract
from huntdesk.xql_lint import known_fields

PROMPTS = Path(__file__).resolve().parents[1] / "prompts"
_TECHNIQUE = re.compile(r"^T\d{4}(\.\d{3})?$")
FALLBACK_BETA = "server-side-fallback-2026-07-01"
LEAD_MAX_TOKENS = 32_000
# Thorough mode thinks hard and writes a lot, so it gets more room. It always streams.
THOROUGH_MAX_TOKENS = 128_000


class AIUnavailable(Exception):
    """Claude can't be reached right now. The message is safe to show to the user."""


@dataclass(frozen=True)
class ArticleForTriage:
    ref: int
    feed: str
    title: str
    summary: str


@dataclass
class TriageResponse:
    items: list[TriageItem] = field(default_factory=list)
    refused: bool = False
    usage: list[Usage] = field(default_factory=list)


@dataclass(frozen=True)
class LeadSource:
    url: str
    title: str
    feed: str
    text: str
    text_source: str  # "page", "summary", or "pasted"
    today: str  # YYYY-MM-DD, for the Sigma rule's date


@dataclass
class LeadResponse:
    draft: LeadDraft | None = None
    refused: bool = False
    truncated: bool = False
    model: str = LEAD_MODEL
    usage: list[Usage] = field(default_factory=list)


@dataclass
class SigmaFixResponse:
    yaml: str | None = None
    usage: list[Usage] = field(default_factory=list)


ExtendKind = Literal[
    "sigma_to_xql", "xql_to_sigma", "more_sigma", "more_xql", "activity_sigma", "activity_xql"
]
# How many items each kind may add, and which list they go in.
EXTEND_LIMITS: dict[str, tuple[str, int]] = {
    "sigma_to_xql": ("xql", 1),
    "xql_to_sigma": ("sigma", 1),
    "more_sigma": ("sigma", 3),
    "more_xql": ("xql", 4),
    "activity_sigma": ("sigma", 1),
    "activity_xql": ("xql", 1),
}


@dataclass(frozen=True)
class ExtendRequest:
    kind: ExtendKind
    lead: str  # the lead's summary, hypothesis, and hunt steps
    existing: str  # the detection content the lead already has
    item: str = ""  # the rule or query to translate
    article: str = ""  # the source text, for "more_sigma" and "more_xql"
    activity: str = ""  # what the hunter pasted, for "activity_sigma" and "activity_xql"
    source_url: str = ""
    today: str = ""


@dataclass
class ExtendResponse:
    sigma_rules: list[SigmaDraft] = field(default_factory=list)
    xql_queries: list[XqlDraft] = field(default_factory=list)
    refused: bool = False
    usage: list[Usage] = field(default_factory=list)


DetectionKind = Literal["sigma", "xql"]


@dataclass(frozen=True)
class ThoroughRequest:
    """Plan coverage from the sources and draft new rules or queries for the gaps."""

    which: DetectionKind
    lead: str  # the lead's summary, hypothesis, and hunt steps
    existing: str  # rules or queries of this kind the lead already has
    article: str  # every source's text
    room: int  # how many new items fit
    profile: str = ""
    source_url: str = ""
    today: str = ""


@dataclass
class ThoroughResponse:
    plan: ThoroughDraft | None = None
    refused: bool = False
    usage: list[Usage] = field(default_factory=list)


@dataclass(frozen=True)
class ReviewRequest:
    """A second, separate look at a set of rules or queries: keep, fix, or drop each one, and
    close real gaps. `judge` says which items get a verdict: "new" (just drafted) or "existing"."""

    which: DetectionKind
    judge: Literal["new", "existing"]
    lead: str
    article: str
    items: str  # every item, numbered E1… and N1…, with its check results
    room: int  # how many gap-closing items fit
    plan: str = ""  # the drafter's behaviour map and blind spots, when there is one
    profile: str = ""
    source_url: str = ""
    today: str = ""


@dataclass
class ReviewResponse:
    review: DetectionReview | None = None
    refused: bool = False
    usage: list[Usage] = field(default_factory=list)


class AIClient(Protocol):
    async def triage(self, articles: list[ArticleForTriage], profile: str) -> TriageResponse: ...

    async def write_lead(
        self, sources: list[LeadSource], profile: str, current: str = ""
    ) -> LeadResponse: ...

    async def fix_sigma(self, rule: str, problems: list[str]) -> SigmaFixResponse: ...

    async def extend(self, request: ExtendRequest) -> ExtendResponse: ...

    async def draft_thorough(self, request: ThoroughRequest) -> ThoroughResponse: ...

    async def review_detections(self, request: ReviewRequest) -> ReviewResponse: ...


def _prompt(name: str) -> str:
    return (PROMPTS / name).read_text(encoding="utf-8")


def untrusted_block(tag: str, attributes: dict[str, str | int], text: str) -> str:
    """Wrap text from the internet so it can't close our tags or pose as instructions."""
    attrs = " ".join(f'{k}="{html.escape(str(v), quote=True)}"' for k, v in attributes.items())
    return f"<{tag} {attrs}>\n{html.escape(text, quote=False)}\n</{tag}>"


def profile_block(profile: str) -> str:
    if not profile.strip():
        return (
            "The hunter hasn't described their environment yet. Assume a general enterprise "
            "with Cortex XDR on Windows and macOS endpoints."
        )
    return (
        "About the hunter's environment (written by the hunter; use it to judge relevance):\n"
        + profile.strip()
    )


def clean_item(item: TriageItem) -> TriageItem:
    """Keep Claude's answer inside the limits we asked for."""
    return item.model_copy(
        update={
            "score": max(0, min(10, item.score)),
            "why": " ".join(item.why.split())[:240],
            "names": [n.strip()[:60] for n in item.names if n.strip()][:4],
            "techniques": [
                t.strip().upper() for t in item.techniques if _TECHNIQUE.match(t.strip().upper())
            ][:4],
            "platforms": list(dict.fromkeys(item.platforms)),
        }
    )


def detection_guide() -> str:
    examples = PROMPTS / "examples"
    return (
        _prompt("detection.md")
        .replace("{{SIGMA_EXAMPLE}}", (examples / "sigma_example.yml").read_text("utf-8").strip())
        .replace("{{XQL_EXAMPLE}}", (examples / "xql_example.xql").read_text("utf-8").strip())
        .strip()
    )


def lead_prompt() -> str:
    return _prompt("lead.md")


def extend_prompt() -> str:
    return _prompt("extend.md").replace("{{DETECTION_GUIDE}}", detection_guide())


def _with_guides(name: str) -> str:
    fields = "\n".join(sorted(known_fields()))
    return (
        _prompt(name)
        .replace("{{DETECTION_GUIDE}}", detection_guide())
        .replace("{{XQL_FIELDS}}", fields)
    )


def thorough_prompt() -> str:
    return _with_guides("thorough.md")


def review_prompt() -> str:
    return _with_guides("review.md")


def strip_fences(text: str) -> str:
    """Claude sometimes wraps code in Markdown fences despite being asked not to."""
    t = text.strip()
    m = re.fullmatch(r"```[a-zA-Z0-9_-]*\n(.*?)\n?```", t, flags=re.S)
    return (m.group(1) if m else t).strip() + "\n"


def _clip(text: str, limit: int) -> str:
    """Fit Claude's prose into limit characters. When it's too long, end on a whole word with
    "…", so a cut never looks like a typo. One very long word (a URL, say) is cut where it must.
    Only for prose: values that must stay exact, like IOCs, are never given an ellipsis."""
    text = text.strip()
    if len(text) <= limit:
        return text
    room = text[: limit - 1]
    space = max(room.rfind(" "), room.rfind("\n"))
    if space > limit // 2:
        room = room[:space]
    return room.rstrip(" \n,;:-\u2013\u2014") + "\u2026"


def _short(text: str, limit: int) -> str:
    return _clip(" ".join(text.split()), limit)


def clean_lead(d: LeadDraft) -> LeadDraft:
    """Keep Claude's lead inside sensible limits."""

    def items(values: list[str], n: int, limit: int = 400) -> list[str]:
        return [_short(v, limit) for v in values if v.strip()][:n]

    return d.model_copy(
        update={
            "title": _short(d.title, 140) or "Untitled lead",
            "summary": d.summary.strip()[:1500],
            "hypothesis": _clip(d.hypothesis, 800),
            "platforms": list(dict.fromkeys(d.platforms)),
            "names": items(d.names, 8, 60),
            "techniques": [
                LeadTechnique(
                    id=t.id.strip().upper(), name=_short(t.name, 80), how=_short(t.how, 300)
                )
                for t in d.techniques
                if _TECHNIQUE.match(t.id.strip().upper())
            ][:12],
            "telemetry": items(d.telemetry, 10, 200),
            "hunt_steps": [
                HuntStep(title=_short(h.title, 120), detail=_clip(h.detail, 1500))
                for h in d.hunt_steps
                if h.title.strip()
            ][:12],
            "pivots": items(d.pivots, 10),
            "tools": [LeadTool(name=_short(t.name, 60), use=_short(t.use, 300)) for t in d.tools][
                :10
            ],
            "iocs": [
                LeadIOC(type=i.type, value=i.value.strip()[:500], context=_short(i.context, 120))
                for i in d.iocs
                if i.value.strip()
            ][:200],
            "false_positives": items(d.false_positives, 8),
            "confidence_why": _short(d.confidence_why, 400),
        }
    )


def _usage(model: str, response: anthropic.types.Message) -> Usage:
    u = response.usage
    return Usage(
        model=model,
        input_tokens=u.input_tokens or 0,
        output_tokens=u.output_tokens or 0,
        cache_read_tokens=u.cache_read_input_tokens or 0,
        cache_write_tokens=u.cache_creation_input_tokens or 0,
    )


def _beta_usage(response: Any) -> list[Usage]:
    """Token use for every model that worked on the request. With fallbacks, the top-level
    usage only covers the model that answered, so each attempt is read separately."""
    iterations = getattr(response.usage, "iterations", None) or []
    if iterations:
        return [
            Usage(
                model=getattr(it, "model", None) or response.model,
                input_tokens=it.input_tokens or 0,
                output_tokens=it.output_tokens or 0,
                cache_read_tokens=it.cache_read_input_tokens or 0,
                cache_write_tokens=it.cache_creation_input_tokens or 0,
            )
            for it in iterations
        ]
    return [_usage(str(response.model), response)]


@contextlib.contextmanager
def _friendly_errors() -> Iterator[None]:
    try:
        yield
    except anthropic.AuthenticationError as exc:
        raise AIUnavailable(
            "Anthropic didn't accept Hunt Desk's API key or sign-in. Check it in Settings, "
            "then try again."
        ) from exc
    except anthropic.RateLimitError as exc:
        raise AIUnavailable(
            "Claude is rate-limiting requests. Try again in a few minutes."
        ) from exc
    except anthropic.APIConnectionError as exc:
        raise AIUnavailable("Couldn't reach Claude. Check your internet connection.") from exc
    except anthropic.APIStatusError as exc:
        raise AIUnavailable(
            f"Claude returned an error ({exc.status_code}). Try again later."
        ) from exc


NOT_SET_UP = (
    "Claude isn't set up yet, so scoring and lead writing are off. Add your API key in "
    "Settings, or sign in with `ant auth login` and restart Hunt Desk."
)


def _anthropic(api_key: str | None, **options: Any) -> anthropic.AsyncAnthropic:
    """A client using this key, or, with no key, the usual sign-in (ANTHROPIC_API_KEY or
    `ant auth login`)."""
    try:
        if api_key:
            return anthropic.AsyncAnthropic(api_key=api_key, **options)
        return anthropic.AsyncAnthropic(**options)
    except anthropic.AnthropicError as exc:
        raise AIUnavailable(NOT_SET_UP) from exc


async def check_credentials(api_key: str | None) -> str:
    """One free call (listing models) to see whether Anthropic accepts these credentials.
    Returns a problem to show, or "" when they work."""
    try:
        client = _anthropic(api_key, max_retries=1, timeout=20)
    except AIUnavailable as exc:
        return str(exc)
    try:
        await client.models.list(limit=1)
    except anthropic.AuthenticationError:
        return (
            "Anthropic didn't accept that key. Check you copied all of it, and that it hasn't "
            "been deleted in the Claude Console."
        )
    except anthropic.PermissionDeniedError:
        return "Anthropic knows that key but won't let it be used here. Check it in the Console."
    except anthropic.APIConnectionError:
        return (
            "Hunt Desk couldn't reach Anthropic to check the key. Check your internet connection."
        )
    except anthropic.APIStatusError as exc:
        return (
            f"Anthropic couldn't check the key just now (error {exc.status_code}). Try again soon."
        )
    finally:
        await client.close()
    return ""


class ClaudeAI:
    def __init__(self, api_key: str | None = None) -> None:
        self._client = _anthropic(api_key, max_retries=3)

    async def aclose(self) -> None:
        await self._client.close()

    async def triage(self, articles: list[ArticleForTriage], profile: str) -> TriageResponse:
        body = "\n\n".join(
            untrusted_block(
                "article",
                {"ref": a.ref, "feed": a.feed},
                f"Title: {a.title}\nSummary: {a.summary or '(no summary)'}",
            )
            for a in articles
        )
        with _friendly_errors():
            response = await self._client.messages.parse(
                model=TRIAGE_MODEL,
                max_tokens=8000,
                output_config={"effort": "low"},
                system=[
                    {
                        "type": "text",
                        "text": _prompt("triage.md"),
                        "cache_control": {"type": "ephemeral"},
                    },
                    {"type": "text", "text": profile_block(profile)},
                ],
                messages=[{"role": "user", "content": f"<articles>\n{body}\n</articles>"}],
                output_format=TriageBatch,
            )

        usage = [_usage(TRIAGE_MODEL, response)]
        if response.stop_reason == "refusal" or response.parsed_output is None:
            return TriageResponse(refused=True, usage=usage)
        known = {a.ref for a in articles}
        items = [clean_item(i) for i in response.parsed_output.items if i.ref in known]
        return TriageResponse(items=items, usage=usage)

    async def write_lead(
        self, sources: list[LeadSource], profile: str, current: str = ""
    ) -> LeadResponse:
        with _friendly_errors():
            async with self._client.beta.messages.stream(
                model=LEAD_MODEL,
                max_tokens=LEAD_MAX_TOKENS,
                thinking={"type": "adaptive"},
                output_config={"effort": "high"},
                system=[
                    {"type": "text", "text": lead_prompt(), "cache_control": {"type": "ephemeral"}},
                    {"type": "text", "text": profile_block(profile)},
                ],
                messages=[{"role": "user", "content": lead_message(sources, current)}],
                output_format=LeadDraft,
                betas=[FALLBACK_BETA],
                fallbacks="default",
            ) as stream:
                message = await stream.get_final_message()
        usage = _beta_usage(message)
        model = str(message.model)
        if message.stop_reason == "refusal":
            return LeadResponse(refused=True, model=model, usage=usage)
        if message.stop_reason == "max_tokens" or message.parsed_output is None:
            return LeadResponse(truncated=True, model=model, usage=usage)
        return LeadResponse(draft=clean_lead(message.parsed_output), model=model, usage=usage)

    async def fix_sigma(self, rule: str, problems: list[str]) -> SigmaFixResponse:
        listed = "\n".join(f"- {p}" for p in problems)
        with _friendly_errors():
            message = await self._client.beta.messages.parse(
                model=LEAD_MODEL,
                max_tokens=16_000,
                output_config={"effort": "medium"},
                system=_prompt("sigma_fix.md"),
                messages=[
                    {
                        "role": "user",
                        "content": f"<rule>\n{rule}\n</rule>\n\n<problems>\n{listed}\n</problems>",
                    }
                ],
                output_format=SigmaFix,
                betas=[FALLBACK_BETA],
                fallbacks="default",
            )
        usage = _beta_usage(message)
        if message.stop_reason == "refusal" or message.parsed_output is None:
            return SigmaFixResponse(usage=usage)
        return SigmaFixResponse(yaml=strip_fences(message.parsed_output.yaml), usage=usage)

    async def extend(self, request: ExtendRequest) -> ExtendResponse:
        with _friendly_errors():
            async with self._client.beta.messages.stream(
                model=LEAD_MODEL,
                max_tokens=LEAD_MAX_TOKENS,
                thinking={"type": "adaptive"},
                # Translating one rule needs less thought than finding new behaviour to detect.
                output_config={
                    "effort": "high" if request.kind in {"more_sigma", "more_xql"} else "medium"
                },
                system=[
                    {
                        "type": "text",
                        "text": extend_prompt(),
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
                messages=[{"role": "user", "content": extend_message(request)}],
                output_format=ExtraDetections,
                betas=[FALLBACK_BETA],
                fallbacks="default",
            ) as stream:
                message = await stream.get_final_message()
        usage = _beta_usage(message)
        if message.stop_reason == "refusal" or message.parsed_output is None:
            return ExtendResponse(refused=True, usage=usage)
        result = clean_extra(message.parsed_output, request.kind)
        result.usage = usage
        return result

    async def _thorough_call(
        self, system: str, profile: str, content: str, schema: Any
    ) -> tuple[Any, bool, list[Usage]]:
        """One streamed, high-effort Opus call for thorough mode. Returns what Claude sent
        (or None), whether it declined, and what it used."""
        with _friendly_errors():
            async with self._client.beta.messages.stream(
                model=LEAD_MODEL,
                max_tokens=THOROUGH_MAX_TOKENS,
                thinking={"type": "adaptive"},
                output_config={"effort": "xhigh"},
                system=[
                    {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}},
                    {"type": "text", "text": profile_block(profile)},
                ],
                messages=[{"role": "user", "content": content}],
                output_format=schema,
                betas=[FALLBACK_BETA],
                fallbacks="default",
            ) as stream:
                message = await stream.get_final_message()
        usage = _beta_usage(message)
        if message.stop_reason == "refusal" or message.parsed_output is None:
            return None, message.stop_reason == "refusal", usage
        return message.parsed_output, False, usage

    async def draft_thorough(self, request: ThoroughRequest) -> ThoroughResponse:
        plan, refused, usage = await self._thorough_call(
            thorough_prompt(), request.profile, thorough_message(request), ThoroughDraft
        )
        if plan is None:
            return ThoroughResponse(refused=refused, usage=usage)
        return ThoroughResponse(plan=clean_plan(plan, request.which), usage=usage)

    async def review_detections(self, request: ReviewRequest) -> ReviewResponse:
        review, refused, usage = await self._thorough_call(
            review_prompt(), request.profile, review_message(request), DetectionReview
        )
        if review is None:
            return ReviewResponse(refused=refused, usage=usage)
        return ReviewResponse(review=clean_review(review, request.which), usage=usage)


def lead_message(sources: list[LeadSource], current: str = "") -> str:
    """The request for a new lead, or (with `current`) for an update to an existing one."""
    blocks = []
    for n, source in enumerate(sources, start=1):
        attributes: dict[str, str | int] = {
            "url": source.url,
            "title": source.title,
            "feed": source.feed,
            "text": source.text_source,
        }
        if len(sources) > 1 or current:
            attributes = {"n": n, **attributes}
        blocks.append(untrusted_block("article", attributes, source.text))
    summaries = [s.title for s in sources if s.text_source == "summary"]
    notes = [
        f"Only the feed's short summary was available for “{title}”, not the full article."
        for title in summaries
    ]
    today = sources[0].today if sources else ""
    head = "\n".join([f"Today's date: {today}", *notes])
    if current:
        ask = (
            "Update the hunt lead in <current_lead> with what the new article(s) add. Return "
            "the whole lead."
        )
        lead = untrusted_block("current_lead", {}, current)
        return f"{head}\n\n{lead}\n\n" + "\n\n".join(blocks) + f"\n\n{ask}"
    ask = "Write the hunt lead."
    if len(sources) > 1:
        ask = "Write one hunt lead from these articles."
    return f"{head}\n\n" + "\n\n".join(blocks) + f"\n\n{ask}"


def extend_message(request: ExtendRequest) -> str:
    parts = [
        f"Task: {request.kind}",
        f"Today's date: {request.today}",
        f"Article URL: {request.source_url or '(none)'}",
        untrusted_block("lead", {}, request.lead),
        untrusted_block("existing_detections", {}, request.existing),
    ]
    if request.item:
        parts.append(untrusted_block("translate_this", {}, request.item))
    if request.article:
        parts.append(untrusted_block("article", {"url": request.source_url}, request.article))
    if request.activity:
        parts.append(untrusted_block("activity", {}, request.activity))
    return "\n\n".join(parts)


def clean_extra(extra: ExtraDetections, kind: ExtendKind) -> ExtendResponse:
    """Only keep what the task asked for, cleaned the same way as a new lead."""
    which, most = EXTEND_LIMITS[kind]
    if which == "xql":
        return ExtendResponse(xql_queries=_clean_xql(extra.xql_queries)[:most])
    return ExtendResponse(sigma_rules=_clean_sigma(extra.sigma_rules)[:most])


def _detection_noun(which: DetectionKind) -> str:
    return "Sigma rules" if which == "sigma" else "Cortex XDR XQL queries"


def review_item(ref: str, title: str, check: str, text: str) -> str:
    """One rule or query for the reviewer, with what Hunt Desk's own checks said about it."""
    return untrusted_block(
        "item", {"ref": ref, "title": title}, f"Automatic check: {check}\n\n{text}"
    )


def thorough_message(request: ThoroughRequest) -> str:
    noun = _detection_noun(request.which)
    return "\n\n".join(
        [
            f"Task: {request.which}",
            f"Today's date: {request.today}",
            f"Article URL: {request.source_url or '(none)'}",
            untrusted_block("lead", {}, request.lead),
            untrusted_block("existing_detections", {}, request.existing),
            untrusted_block("article", {"url": request.source_url}, request.article),
            f"Map the behaviour and blind spots, then write up to {request.room} new {noun} "
            "for what the existing ones don't cover. Write only "
            f"{noun}; leave the other list empty.",
        ]
    )


def review_message(request: ReviewRequest) -> str:
    noun = _detection_noun(request.which)
    if request.judge == "new":
        ask = (
            "Give a verdict for every N item. The E items are already on the lead: don't give "
            "them verdicts, but drop any N item that duplicates one."
        )
    else:
        ask = "Give a verdict for every E item."
    parts = [
        f"Task: review {request.which}",
        f"Today's date: {request.today}",
        f"Article URL: {request.source_url or '(none)'}",
        untrusted_block("lead", {}, request.lead),
        untrusted_block("article", {"url": request.source_url}, request.article),
    ]
    if request.plan:
        parts.append(untrusted_block("drafter_plan", {}, request.plan))
    parts += [
        # Each item is already its own escaped block (see review_item).
        f"<items>\n{request.items}\n</items>",
        f"{ask} Then write up to {request.room} new {noun} for real gaps (none if there "
        f"aren't any), and only {noun}.",
    ]
    return "\n\n".join(parts)


def _clean_sigma(rules: list[SigmaDraft]) -> list[SigmaDraft]:
    return [
        SigmaDraft(
            title=_short(r.title, 120),
            purpose=_short(r.purpose, 400),
            yaml=strip_fences(r.yaml)[:20_000],
        )
        for r in rules
        if r.yaml.strip()
    ]


def _clean_xql(queries: list[XqlDraft]) -> list[XqlDraft]:
    return [
        XqlDraft(
            title=_short(q.title, 120),
            purpose=_short(q.purpose, 400),
            query=strip_fences(q.query)[:20_000],
        )
        for q in queries
        if q.query.strip()
    ]


def clean_plan(plan: ThoroughDraft, which: DetectionKind) -> ThoroughDraft:
    """Keep only the kind asked for, with every text cut to a sane length."""
    return ThoroughDraft(
        behaviours=[
            Behaviour(
                stage=_short(b.stage, 60),
                behaviour=_short(b.behaviour, 400),
                evidence=_short(b.evidence, 400),
                telemetry=_short(b.telemetry, 300),
                covered_by=[_short(t, 120) for t in b.covered_by][:12],
            )
            for b in plan.behaviours
        ][:40],
        blind_spots=[_short(b, 400) for b in plan.blind_spots if b.strip()][:20],
        sigma_rules=_clean_sigma(plan.sigma_rules) if which == "sigma" else [],
        xql_queries=_clean_xql(plan.xql_queries) if which == "xql" else [],
    )


def clean_review(review: DetectionReview, which: DetectionKind) -> DetectionReview:
    return DetectionReview(
        verdicts=[
            ItemVerdict(
                ref=v.ref.strip().upper()[:8],
                action=v.action,
                why=_short(v.why, 800),
                fixed=strip_fences(v.fixed)[:20_000] if v.action == "fix" else "",
            )
            for v in review.verdicts
        ][:40],
        new_sigma_rules=_clean_sigma(review.new_sigma_rules) if which == "sigma" else [],
        new_xql_queries=_clean_xql(review.new_xql_queries) if which == "xql" else [],
        coverage=[
            CoverageLine(
                behaviour=_short(c.behaviour, 300),
                covered_by=[_short(t, 120) for t in c.covered_by][:12],
            )
            for c in review.coverage
        ][:40],
        blind_spots=[_short(b, 400) for b in review.blind_spots if b.strip()][:20],
        summary=_short(review.summary, 1000),
    )


class FakeAI:
    """Deterministic stand-in used by tests and by HUNTDESK_FAKE_AI=1. Never calls the network."""

    KEYWORDS: ClassVar[dict[str, tuple[str, int]]] = {
        "macos": ("macOS", 3),
        "osascript": ("macOS", 2),
        "launchagent": ("macOS", 2),
        "windows": ("Windows", 1),
        "driver": ("Windows", 2),
        "ransomware": ("Windows", 2),
        "stealer": ("Other", 3),
        "phishing": ("Other", 1),
    }

    def __init__(self) -> None:
        self.calls: list[list[ArticleForTriage]] = []
        self.refuse_titles: set[str] = set()
        self.lead_calls: list[LeadSource] = []  # the first source of each lead request
        self.lead_requests: list[tuple[list[LeadSource], str]] = []
        self.fix_calls: list[str] = []
        self.lead_delay = 0.0
        self.extend_calls: list[ExtendRequest] = []
        self.refuse_extend = False
        self.thorough_calls: list[ThoroughRequest] = []
        self.review_calls: list[ReviewRequest] = []
        self.refuse_review = False

    async def triage(self, articles: list[ArticleForTriage], profile: str) -> TriageResponse:
        self.calls.append(articles)
        if any(a.title in self.refuse_titles for a in articles):
            return TriageResponse(refused=True, usage=[Usage(TRIAGE_MODEL, 100, 0)])
        items = []
        for a in articles:
            text = f"{a.title} {a.summary}".lower()
            score, platforms = 2, []
            for word, (platform, weight) in self.KEYWORDS.items():
                if word in text:
                    score += weight
                    if platform != "Other":
                        platforms.append(platform)
            items.append(
                clean_item(
                    TriageItem(
                        ref=a.ref,
                        score=score,
                        why=f"Test score for “{a.title[:40]}”.",
                        huntable=score >= 5,
                        has_iocs="ioc" in text,
                        platforms=platforms,  # type: ignore[arg-type]
                        names=["TestStealer"] if "stealer" in text else [],
                        techniques=["T1059.002"] if "osascript" in text else [],
                    )
                )
            )
        return TriageResponse(
            items=items, usage=[Usage(TRIAGE_MODEL, 400 * len(articles), 60 * len(articles))]
        )

    async def write_lead(
        self, sources: list[LeadSource], profile: str, current: str = ""
    ) -> LeadResponse:
        source = sources[0]
        self.lead_calls.append(source)
        self.lead_requests.append((list(sources), current))
        if self.lead_delay:
            await asyncio.sleep(self.lead_delay)
        usage = [Usage(LEAD_MODEL, 6000, 3000)]
        if any(s.title in self.refuse_titles for s in sources):
            return LeadResponse(refused=True, usage=usage)
        found = [f for s in sources for f in extract(s.text)[:5]]
        iocs = [LeadIOC(type=f.type, value=f.value, context="From the article") for f in found]  # type: ignore[arg-type]
        iocs.append(LeadIOC(type="domain", value="suggested-c2.test", context="Guess, not in text"))
        if current:
            title = json.loads(current).get("title", "Lead") + " (updated)"
        elif len(sources) > 1:
            title = f"Joint hunt: {len(sources)} articles"
        else:
            title = f"Hunt: {source.title[:80]}"
        titles = ", ".join(f"“{s.title}”" for s in sources)
        draft = LeadDraft(
            title=title,
            summary=f"Test lead written from the {source.text_source} of {titles}.",
            hypothesis="If this activity is in our environment, we would see osascript reading "
            "JavaScript from stdin in process events.",
            platforms=["macOS"],
            names=["TestStealer"],
            techniques=[
                LeadTechnique(
                    id="T1059.002",
                    name="Command and Scripting Interpreter: AppleScript",
                    how=(
                        "A shell script pipes JavaScript for Automation into osascript on stdin,"
                        " so no script file ever touches the disk, then reads the Keychain"
                        " with security find-generic-password."
                    ),
                ),
                LeadTechnique(id="not-an-id", name="Junk", how="Dropped by cleanup."),
            ],
            telemetry=["Cortex XDR process events (macOS)"],
            hunt_steps=[
                HuntStep(
                    title="Sweep for stdin-fed osascript",
                    detail="Look for osascript -l JavaScript with no script argument.",
                ),
                HuntStep(title="Check the parent", detail="See what piped the script in."),
            ],
            pivots=["Pivot on the parent command line to find the delivery script."],
            tools=[LeadTool(name="VirusTotal", use="Check hashes from the article.")],
            iocs=iocs,
            false_positives=["MDM scripts that pipe JXA into osascript."],
            confidence="medium" if source.text_source == "page" else "low",
            confidence_why="Test confidence.",
        )
        return LeadResponse(draft=clean_lead(draft), usage=usage)

    async def extend(self, request: ExtendRequest) -> ExtendResponse:
        self.extend_calls.append(request)
        if self.lead_delay:
            await asyncio.sleep(self.lead_delay)
        usage = [Usage(LEAD_MODEL, 3000, 1500)]
        if self.refuse_extend:
            return ExtendResponse(refused=True, usage=usage)
        extra = ExtraDetections(sigma_rules=[], xql_queries=[])
        if request.kind == "sigma_to_xql":
            extra.xql_queries = [
                XqlDraft(title="Matching query", purpose="Same logic as the rule.", query=FAKE_XQL)
            ]
        elif request.kind == "xql_to_sigma":
            extra.sigma_rules = [
                SigmaDraft(
                    title="Matching rule", purpose="Same logic as the query.", yaml=FAKE_SIGMA
                )
            ]
        elif request.kind == "more_sigma" and request.existing == "(none yet)":
            extra.sigma_rules = [
                SigmaDraft(title="Stdin JXA", purpose="Fires on stdin-fed JXA.", yaml=FAKE_SIGMA),
                SigmaDraft(title="Needs a fix", purpose="Needs a fix.", yaml=FAKE_SIGMA_BROKEN),
            ]
        elif request.kind == "more_sigma":
            extra.sigma_rules = [
                SigmaDraft(title="Extra persistence rule", purpose="Persistence.", yaml=FAKE_SIGMA),
                SigmaDraft(
                    title="Extra broken rule", purpose="Needs a fix.", yaml=FAKE_SIGMA_BROKEN
                ),
            ]
        elif request.kind == "more_xql":
            extra.xql_queries = [
                XqlDraft(title="Sweep", purpose="Baseline.", query=FAKE_XQL),
                XqlDraft(title="Odd field", purpose="Uses a made-up field.", query=FAKE_XQL_ODD),
            ]
        elif request.kind == "activity_sigma":
            extra.sigma_rules = [
                SigmaDraft(title="Pasted activity", purpose="Your activity.", yaml=FAKE_SIGMA)
            ]
        else:
            extra.xql_queries = [
                XqlDraft(title="Pasted activity", purpose="Your activity.", query=FAKE_XQL)
            ]
        result = clean_extra(extra, request.kind)
        result.usage = usage
        return result

    async def draft_thorough(self, request: ThoroughRequest) -> ThoroughResponse:
        """Drafts three Sigma rules (one sound, one duplicate, one broken) or two XQL queries
        (one sound, one with a made-up field), so the review has something to do."""
        self.thorough_calls.append(request)
        if self.lead_delay:
            await asyncio.sleep(self.lead_delay)
        usage = [Usage(LEAD_MODEL, 9000, 6000)]
        plan = ThoroughDraft(
            behaviours=[
                Behaviour(
                    stage="Execution",
                    behaviour="osascript runs JavaScript for Automation read from stdin.",
                    evidence="pipes JXA into osascript",
                    telemetry="Process events: image and command line.",
                    covered_by=[],
                ),
                Behaviour(
                    stage="Persistence",
                    behaviour="A LaunchAgent relaunches the stealer at login.",
                    evidence="installs a LaunchAgent",
                    telemetry="File events under ~/Library/LaunchAgents.",
                    covered_by=[],
                ),
            ],
            blind_spots=["Keychain reads through the Security framework leave no process event."],
            sigma_rules=[
                SigmaDraft(title="Stdin JXA", purpose="Fires on stdin-fed JXA.", yaml=FAKE_SIGMA),
                SigmaDraft(title="Stdin JXA again", purpose="Same thing.", yaml=FAKE_SIGMA),
                SigmaDraft(title="Broken rule", purpose="Needs a fix.", yaml=FAKE_SIGMA_BROKEN),
            ],
            xql_queries=[
                XqlDraft(title="Sweep", purpose="Baseline.", query=FAKE_XQL),
                XqlDraft(title="Odd field", purpose="Uses a made-up field.", query=FAKE_XQL_ODD),
            ],
        )
        return ThoroughResponse(plan=clean_plan(plan, request.which), usage=usage)

    async def review_detections(self, request: ReviewRequest) -> ReviewResponse:
        """New items: keeps the first, drops the second, fixes the rest. Existing items: keeps
        the first, fixes the second, drops the rest. Always adds one item for a gap."""
        self.review_calls.append(request)
        if self.lead_delay:
            await asyncio.sleep(self.lead_delay)
        usage = [Usage(LEAD_MODEL, 12000, 5000)]
        if self.refuse_review:
            return ReviewResponse(refused=True, usage=usage)
        prefix = "N" if request.judge == "new" else "E"
        refs = re.findall(rf'ref="({prefix}\d+)"', request.items)
        fixed = FAKE_SIGMA_FIXED if request.which == "sigma" else FAKE_XQL
        verdicts = []
        for n, ref in enumerate(refs):
            if prefix == "N":
                action = "keep" if n == 0 else "drop" if n == 1 else "fix"
            else:
                action = "keep" if n == 0 else "fix" if n == 1 else "drop"
            verdicts.append(
                ItemVerdict(
                    ref=ref,
                    action=action,  # type: ignore[arg-type]
                    why=f"Test verdict: {action}.",
                    fixed=fixed if action == "fix" else "",
                )
            )
        review = DetectionReview(
            verdicts=verdicts,
            new_sigma_rules=[
                SigmaDraft(title="LaunchAgent persistence", purpose="Gap.", yaml=FAKE_SIGMA_GAP)
            ],
            new_xql_queries=[XqlDraft(title="LaunchAgent writes", purpose="Gap.", query=FAKE_XQL)],
            coverage=[
                CoverageLine(behaviour="Stdin-fed JXA", covered_by=["Stdin JXA"]),
                CoverageLine(behaviour="Keychain theft", covered_by=[]),
            ],
            blind_spots=["Keychain reads through the Security framework leave no process event."],
            summary="Test review of the set.",
        )
        return ReviewResponse(review=clean_review(review, request.which), usage=usage)

    async def fix_sigma(self, rule: str, problems: list[str]) -> SigmaFixResponse:
        self.fix_calls.append(rule)
        return SigmaFixResponse(yaml=FAKE_SIGMA, usage=[Usage(LEAD_MODEL, 800, 400)])


FAKE_SIGMA = """title: Osascript JXA From Stdin
id: 6f1f3f3e-6b8e-4c1e-9a55-0d2c4a1b7e10
status: experimental
description: Detects osascript reading JavaScript for Automation from stdin.
references:
    - https://feeds.example.com/posts/macos-stealer
author: Hunt Desk draft
date: 2026-12-08
tags:
    - attack.execution
    - attack.t1059.002
logsource:
    category: process_creation
    product: macos
detection:
    selection:
        Image|endswith: '/osascript'
        CommandLine|endswith: '-l JavaScript'
    condition: selection
falsepositives:
    - MDM scripts
level: medium
"""
FAKE_SIGMA_BROKEN = FAKE_SIGMA.replace(
    "logsource:\n    category: process_creation\n    product: macos\n", ""
)
FAKE_SIGMA_FIXED = FAKE_SIGMA.replace("title: Osascript JXA From Stdin", "title: Fixed Rule")
FAKE_SIGMA_GAP = FAKE_SIGMA.replace(
    "title: Osascript JXA From Stdin", "title: LaunchAgent Written By Osascript"
)
FAKE_XQL = """// Every stdin-fed JXA osascript, with its parent.
dataset = xdr_data
| filter agent_os_type = ENUM.AGENT_OS_MAC and event_type = ENUM.PROCESS
    and action_process_image_name = "osascript"
| fields _time, agent_hostname, action_process_image_command_line, actor_process_command_line
"""
FAKE_XQL_ODD = """dataset = xdr_data
| filter made_up_field = "x"
| fields _time, agent_hostname
"""
