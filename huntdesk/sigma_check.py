"""Checks Sigma rules with pySigma: the rule must parse, its condition must make sense, and it
must pass pySigma's built-in quality checks."""

from __future__ import annotations

from dataclasses import dataclass, field

import yaml
from sigma.collection import SigmaCollection
from sigma.exceptions import SigmaError
from sigma.rule import SigmaRule
from sigma.validation import SigmaValidator
from sigma.validators.core import validators

# Checks that only make sense across a whole rule repository, not one draft rule.
_SKIP = {"duplicate_filename", "duplicate_name", "duplicate_title", "filename_length"}
_CHECKS = [v for name, v in validators.items() if name not in _SKIP]


@dataclass
class SigmaResult:
    ok: bool
    problems: list[str] = field(default_factory=list)


def check_sigma(text: str) -> SigmaResult:
    try:
        collection = SigmaCollection.from_yaml(text, collect_errors=True)
    except yaml.YAMLError as exc:
        first = str(exc).splitlines()[0] if str(exc) else "not valid YAML"
        return SigmaResult(False, [f"The YAML couldn't be read: {first}"])
    except SigmaError as exc:
        return SigmaResult(False, [str(exc)])
    problems = [str(e) for e in collection.errors]
    if not collection.rules and not problems:
        problems.append("No Sigma rule was found.")
    for rule in collection.rules:
        if isinstance(rule, SigmaRule):
            try:
                for condition in rule.detection.parsed_condition:
                    condition.parse()
            except SigmaError as exc:
                problems.append(str(exc))
    if not problems:
        # A new validator each time: pySigma's validators remember the rule IDs they've seen.
        for issue in SigmaValidator(_CHECKS).validate_rules(iter(collection.rules)):  # type: ignore[arg-type]
            problems.append(f"{issue.description} ({issue.severity.name.lower()})")
    return SigmaResult(not problems, problems)
