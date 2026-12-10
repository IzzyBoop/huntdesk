"""A light check of Cortex XQL. It catches structural mistakes (unbalanced brackets, unknown
stages, a missing dataset) and flags fields that aren't in Hunt Desk's list of common xdr_data
fields. It can't prove a query is right: only running it in Cortex can."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

FIELDS_FILE = Path(__file__).parent / "reference" / "xql_fields.txt"

STAGES = frozenset(
    {
        "alter",
        "arrayexpand",
        "bin",
        "call",
        "comp",
        "config",
        "dedup",
        "fields",
        "filter",
        "getrole",
        "iploc",
        "join",
        "limit",
        "replacenull",
        "sort",
        "tag",
        "target",
        "top",
        "transaction",
        "union",
        "view",
        "windowcomp",
    }
)
_WORDS = frozenset(
    {
        "and",
        "or",
        "not",
        "in",
        "contains",
        "as",
        "by",
        "asc",
        "desc",
        "true",
        "false",
        "null",
        "type",
        "inner",
        "left",
        "right",
        "conflict_strategy",
        "addrawdata",
        "dataset",
        "preset",
        "datamodel",
        "incidr",
        "incidr6",
        "span",
        "timeshift",
        "start",
        "end",
        "keepnulls",
        "value",
        "show",
        "case_sensitive",
        "timeframe",
    }
)
_IDENT = re.compile(r"[a-z_][a-z0-9_]*")


@dataclass
class XqlResult:
    problems: list[str] = field(default_factory=list)
    unknown_fields: list[str] = field(default_factory=list)


@cache
def known_fields() -> frozenset[str]:
    lines = FIELDS_FILE.read_text(encoding="utf-8").splitlines()
    return frozenset(s.strip() for s in lines if s.strip() and not s.startswith("#"))


def _code_only(query: str) -> tuple[str, list[str]]:
    """The query with comments removed and each string replaced by a placeholder, plus problems
    such as a string that never ends."""
    out: list[str] = []
    problems: list[str] = []
    i, n = 0, len(query)
    while i < n:
        ch = query[i]
        if query.startswith("//", i):
            end = query.find("\n", i)
            i = n if end == -1 else end
            continue
        if query.startswith("/*", i):
            end = query.find("*/", i + 2)
            if end == -1:
                problems.append("A /* comment */ is never closed.")
                break
            i = end + 2
            continue
        if ch in "\"'":
            j = i + 1
            while j < n and query[j] != ch:
                j += 2 if query[j] == "\\" else 1
            if j >= n:
                problems.append(f"A string starting with {ch} is never closed.")
                break
            out.append('""')
            i = j + 1
            continue
        out.append(ch)
        i += 1
    return "".join(out), problems


def _split_stages(code: str) -> list[str]:
    stages: list[str] = []
    current: list[str] = []
    depth = 0
    for ch in code:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        if ch == "|" and depth == 0:
            stages.append("".join(current))
            current = []
        else:
            current.append(ch)
    stages.append("".join(current))
    return stages


def lint_xql(query: str) -> XqlResult:
    result = XqlResult()
    code, problems = _code_only(query)
    result.problems += problems
    if problems:
        return result
    if code.count("(") != code.count(")"):
        result.problems.append("The round brackets ( ) don't balance.")
    if code.count("[") != code.count("]"):
        result.problems.append("The square brackets [ ] don't balance.")

    stages = _split_stages(code)
    head = stages[0].strip()
    if not re.match(r"^(dataset|preset|datamodel)\b", head):
        result.problems.append("The query should start with “dataset = …” (or preset/datamodel).")
    # Pipes inside a join or union sub-query belong to that sub-query, so check every stage
    # that follows a pipe anywhere in the query.
    for match in re.finditer(r"\|\s*([a-z_]+)", code):
        if match.group(1) not in STAGES:
            result.problems.append(f"“{match.group(1)}” isn't a stage XQL knows.")

    datasets = set(re.findall(r"\bdataset\s*=\s*([a-z0-9_]+)", code))
    if datasets and datasets <= {"xdr_data"}:
        result.unknown_fields = _unknown_fields(code)
    return result


def _unknown_fields(code: str) -> list[str]:
    defined = set(re.findall(r"\bas\s+([a-z_][a-z0-9_]*)", code))
    defined |= set(re.findall(r"\b(?:alter|,)\s*([a-z_][a-z0-9_]*)\s*=(?!=)", code))
    defined |= set(re.findall(r"\bconfig\s+([a-z_][a-z0-9_]*)", code))
    datasets = set(re.findall(r"\b(?:dataset|preset)\s*=\s*([a-z0-9_]+)", code))
    known = known_fields()
    unknown: list[str] = []
    for m in _IDENT.finditer(code):
        name = m.group(0)
        before = code[m.start() - 1] if m.start() else " "
        after = code[m.end() :].lstrip()[:1]
        if (
            before.isalnum()
            or before == "_"
            or (before == "." and code[: m.start()].endswith("ENUM."))
        ):
            continue
        if after == "(" or "_" not in name:
            continue
        if name in _WORDS or name in defined or name in datasets or name in known:
            continue
        if name not in unknown:
            unknown.append(name)
    return unknown
