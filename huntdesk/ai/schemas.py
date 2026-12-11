"""Shapes of what Claude sends back. Kept deliberately small and strict."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Platform = Literal["Windows", "macOS", "Linux", "Cloud", "Network", "Mobile", "Other"]
PLATFORMS: tuple[str, ...] = ("Windows", "macOS", "Linux", "Cloud", "Network", "Mobile", "Other")


class TriageItem(BaseModel):
    ref: int = Field(description="The ref number of the article being scored.")
    score: int = Field(description="Hunt value from 0 (none) to 10 (hunt this now).")
    why: str = Field(description="One plain sentence, under 25 words, on why it scored that.")
    huntable: bool = Field(
        description="True if it describes concrete behaviour or indicators a hunter could search "
        "endpoint or network telemetry for."
    )
    has_iocs: bool = Field(description="True if the text itself lists indicators of compromise.")
    platforms: list[Platform] = Field(description="Platforms affected. Empty if none apply.")
    names: list[str] = Field(
        description="Up to 4 malware families, tools, or threat actors named in the article."
    )
    techniques: list[str] = Field(
        description="Up to 4 MITRE ATT&CK technique IDs clearly described, like T1059.002."
    )


class TriageBatch(BaseModel):
    items: list[TriageItem]


IocType = Literal[
    "sha256",
    "sha1",
    "md5",
    "ipv4",
    "ipv6",
    "domain",
    "url",
    "email",
    "file_name",
    "file_path",
    "registry",
    "mutex",
    "user_agent",
    "command_line",
    "other",
]


class LeadTechnique(BaseModel):
    id: str = Field(description="MITRE ATT&CK technique ID, like T1059.002.")
    name: str = Field(description="The technique's ATT&CK name.")
    how: str = Field(description="One sentence on how this threat uses it.")


class HuntStep(BaseModel):
    title: str = Field(description="A short imperative heading, like 'Find stdin-fed osascript'.")
    detail: str = Field(
        description="What to look for and why, in 2-5 plain sentences. Name the telemetry and "
        "fields to use, and what a true positive looks like."
    )


class LeadTool(BaseModel):
    name: str = Field(description="An open-source or free tool or service.")
    use: str = Field(description="One sentence on what to use it for in this hunt.")


class LeadIOC(BaseModel):
    type: IocType
    value: str = Field(description="The indicator exactly as the article gives it, refanged.")
    context: str = Field(description="A few words on what it is, like 'second-stage C2'.")


class SigmaDraft(BaseModel):
    title: str = Field(description="What the rule detects, in a few words.")
    purpose: str = Field(description="One sentence on when it fires and how noisy to expect it.")
    yaml: str = Field(description="One complete Sigma rule in YAML.")


class XqlDraft(BaseModel):
    title: str = Field(description="What the query hunts for, in a few words.")
    purpose: str = Field(description="One sentence on what to do with the results.")
    query: str = Field(description="One complete Cortex XDR XQL query.")


class LeadDraft(BaseModel):
    """The lead itself. Sigma rules and XQL queries are written separately, when the hunter
    asks, and stored next to these fields as sigma_rules and xql_queries."""

    title: str = Field(description="A short, specific lead title a hunter would scan in a list.")
    summary: str = Field(description="2-4 sentences: what happened and why it matters now.")
    hypothesis: str = Field(
        description="One testable hunt hypothesis: 'If <actor/behaviour> is in our environment, "
        "we would see <observable> in <telemetry>.'"
    )
    platforms: list[Platform]
    names: list[str] = Field(description="Malware families, tools, or actors involved.")
    techniques: list[LeadTechnique]
    telemetry: list[str] = Field(
        description="The data sources the hunt needs, like 'Cortex XDR process events (macOS)'."
    )
    hunt_steps: list[HuntStep] = Field(description="The hunt in order, usually 4-8 steps.")
    pivots: list[str] = Field(
        description="Ways to pivot from a first hit to related activity, one sentence each."
    )
    tools: list[LeadTool]
    iocs: list[LeadIOC] = Field(description="Indicators the sources give. Don't invent any.")
    false_positives: list[str] = Field(description="Legitimate activity that looks similar.")
    confidence: Literal["low", "medium", "high"] = Field(
        description="How well the source supports this hunt."
    )
    confidence_why: str = Field(description="One sentence on why that confidence.")


class ExtraDetections(BaseModel):
    sigma_rules: list[SigmaDraft] = Field(description="New Sigma rules, if the task asks for any.")
    xql_queries: list[XqlDraft] = Field(description="New XQL queries, if the task asks for any.")


class SigmaFix(BaseModel):
    yaml: str = Field(description="The corrected Sigma rule in YAML.")


# ---- Thorough detection writing ------------------------------------------------------------
class Behaviour(BaseModel):
    stage: str = Field(
        description="The attack stage, like 'Delivery', 'Execution', 'Persistence', 'Defence "
        "evasion', 'Collection', or 'Command and control'."
    )
    behaviour: str = Field(description="One sentence on the concrete, observable behaviour.")
    evidence: str = Field(
        description="A short quote or close paraphrase from the sources that shows it."
    )
    telemetry: str = Field(description="The events and fields that would show it.")
    covered_by: list[str] = Field(
        description="Titles of existing rules or queries that already detect it. Empty if none."
    )


class ThoroughDraft(BaseModel):
    behaviours: list[Behaviour] = Field(
        description="Every detectable behaviour the sources describe, in attack order."
    )
    blind_spots: list[str] = Field(
        description="Behaviour that can't be detected well with the hunter's telemetry, or that "
        "an attacker could easily vary, one sentence each."
    )
    sigma_rules: list[SigmaDraft] = Field(description="New Sigma rules, if the task asks.")
    xql_queries: list[XqlDraft] = Field(description="New XQL queries, if the task asks.")


ReviewAction = Literal["keep", "fix", "drop"]


class ItemVerdict(BaseModel):
    ref: str = Field(description="The ref of the rule or query being judged, like N1 or E2.")
    action: ReviewAction
    why: str = Field(
        description="1-3 plain sentences: whether the sources support it, whether it will run, "
        "how noisy it will be, whether it duplicates another, and how easy it is to evade."
    )
    fixed: str = Field(
        description="The complete corrected rule or query when action is 'fix'. Empty otherwise."
    )


class CoverageLine(BaseModel):
    behaviour: str = Field(description="A behaviour from the sources, in a few words.")
    covered_by: list[str] = Field(
        description="Titles of the rules or queries that detect it once your changes are made. "
        "Empty if nothing does."
    )


class DetectionReview(BaseModel):
    verdicts: list[ItemVerdict]
    new_sigma_rules: list[SigmaDraft] = Field(
        description="New Sigma rules that close real gaps, if the task is about Sigma."
    )
    new_xql_queries: list[XqlDraft] = Field(
        description="New XQL queries that close real gaps, if the task is about XQL."
    )
    coverage: list[CoverageLine] = Field(
        description="Every behaviour in the sources, and what detects it after your changes."
    )
    blind_spots: list[str] = Field(
        description="What still can't be detected, or is easy to evade, one sentence each."
    )
    summary: str = Field(description="2-3 plain sentences on the set as a whole.")
