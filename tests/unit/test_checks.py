from __future__ import annotations

from pathlib import Path

from huntdesk.ai.client import FAKE_SIGMA, FAKE_XQL, strip_fences
from huntdesk.sigma_check import check_sigma
from huntdesk.xql_lint import lint_xql

EXAMPLES = Path(__file__).resolve().parents[2] / "huntdesk" / "prompts" / "examples"


def test_good_sigma_rule_passes() -> None:
    assert check_sigma(FAKE_SIGMA).ok
    assert check_sigma((EXAMPLES / "sigma_example.yml").read_text()).ok


def test_sigma_problems_are_reported() -> None:
    no_logsource = FAKE_SIGMA.replace(
        "logsource:\n    category: process_creation\n    product: macos\n", ""
    )
    result = check_sigma(no_logsource)
    assert not result.ok
    assert "Sigma rule must have a log source" in result.problems


def test_sigma_condition_naming_a_missing_selection_fails() -> None:
    result = check_sigma(FAKE_SIGMA.replace("condition: selection", "condition: sel"))
    assert not result.ok
    assert any("not defined" in p for p in result.problems)


def test_sigma_quality_checks_run() -> None:
    no_id = "\n".join(line for line in FAKE_SIGMA.splitlines() if not line.startswith("id:"))
    result = check_sigma(no_id)
    assert not result.ok
    assert any("no identifier" in p.lower() for p in result.problems)


def test_sigma_junk_is_handled() -> None:
    assert not check_sigma("title: [unclosed").ok
    assert check_sigma("").problems == ["No Sigma rule was found."]
    assert not check_sigma("- a\n- b").ok


def test_users_own_xql_hunt_lints_clean() -> None:
    blocks = (EXAMPLES / "xql_example.xql").read_text().split("\n\n\n")
    queries = [b for b in blocks if "dataset" in b]
    assert len(queries) == 4
    for q in queries:
        result = lint_xql(q)
        assert result.problems == [], q
        assert result.unknown_fields == [], q


def test_xql_problems_and_unknown_fields() -> None:
    assert lint_xql(FAKE_XQL).problems == []
    result = lint_xql('dataset = xdr_data | filter made_up_field = "a|b" | sortt desc _time')
    assert result.problems == ["“sortt” isn't a stage XQL knows."]
    assert result.unknown_fields == ["made_up_field"]
    assert lint_xql("filter x = 1").problems == [
        "The query should start with “dataset = …” (or preset/datamodel)."
    ]
    assert lint_xql('dataset = xdr_data | filter x = "open').problems == [
        'A string starting with " is never closed.'
    ]
    assert (
        "The round brackets ( ) don't balance."
        in lint_xql("dataset = xdr_data | filter (a_b = 1").problems
    )


def test_xql_aliases_and_other_datasets_are_not_flagged() -> None:
    q = (
        "dataset = xdr_data | alter my_host = agent_hostname "
        "| comp count() as hit_count by my_host | filter hit_count > 2"
    )
    assert lint_xql(q).unknown_fields == []
    assert lint_xql("dataset = panw_ngfw_traffic_raw | filter some_field = 1").unknown_fields == []


def test_strip_fences() -> None:
    assert strip_fences("```yaml\ntitle: x\n```") == "title: x\n"
    assert strip_fences("title: x") == "title: x\n"


def test_checking_the_same_rule_twice_still_passes() -> None:
    # pySigma's validators remember rule IDs; each check must start fresh.
    assert check_sigma(FAKE_SIGMA).ok
    assert check_sigma(FAKE_SIGMA).ok
