"""The shared condition cases (condition shape of 20 December 2026), run
unchanged against conditions.py: every case whose `run` names assignment."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from dotmac_workforce import Fact
from dotmac_workforce import conditions as c

CASES_FILE = Path(__file__).parent / "cases" / "condition-shape-cases.json"
CASES_SHA256 = "aa49e3f51e9102918a97759e54905ef41eb3d55635d99ec5a1d291eeb583b08f"
DATA = json.loads(CASES_FILE.read_text())
MINE = [case for case in DATA["cases"] if "assignment" in case["run"]]
KINDS = {
    kind: {f["key"]: Fact(**{**f, "values": tuple(f.get("values", ()))}) for f in facts}
    for kind, facts in DATA["facts"].items()
}


def test_cases_file_is_the_one_handed_over() -> None:
    assert hashlib.sha256(CASES_FILE.read_bytes()).hexdigest() == CASES_SHA256


def test_assignment_runs_twenty_four_cases() -> None:
    assert len(MINE) == 24


@pytest.mark.parametrize(
    "case", [x for x in MINE if x["kind"] == "save"], ids=lambda x: x["id"]
)
def test_save_cases(case: dict) -> None:
    covered = [KINDS[k] for k in case["subject_types"]]
    expect = case["expect"]
    try:
        saved = c.clean_conditions(
            case["conditions"],
            covered,
            all_kinds=True,
            known_values=case.get("known_values"),
        )
    except c.ConditionError as exc:
        assert expect.get("refused") == exc.code, (exc.code, exc.index)
        assert expect["index"] == exc.index
    else:
        assert "refused" not in expect, saved
        assert saved == expect["saved"]


@pytest.mark.parametrize(
    "case", [x for x in MINE if x["kind"] == "match"], ids=lambda x: x["id"]
)
def test_match_cases(case: dict) -> None:
    ok, results = c.judge_all(
        case["conditions"], KINDS[case["subject_type"]], case["facts"]
    )
    assert results == case["expect"]["results"]
    assert ok is case["expect"]["matched"]


def test_declarations_refused() -> None:
    for bad in (
        {"key": "Region", "label": "x", "value_type": "string"},
        {"key": "a", "label": "", "value_type": "string"},
        {"key": "a", "label": "x", "value_type": "integer"},
        {"key": "a", "label": "x", "value_type": "nonsense"},
        {"key": "a", "label": "x", "value_type": "enum"},
        {"key": "a", "label": "x", "value_type": "string", "values": ("q",)},
        {"key": "a", "label": "x", "value_type": "uuid", "many": True},
    ):
        with pytest.raises(c.FactDeclarationError):
            Fact(**bad)
    assert Fact("p", "Place", "place").many is True
    with pytest.raises(c.FactDeclarationError):
        c.check_declarations(
            {
                "x": [Fact("a", "A", "string")],
                "y": [Fact("a", "A", "string", many=True)],
            }
        )
    with pytest.raises(c.FactDeclarationError):
        c.check_declarations(
            {"x": [Fact("a", "A", "string"), Fact("a", "A", "string")]}
        )


def test_a_rule_without_kinds_may_use_a_fact_one_kind_declares() -> None:
    both = [KINDS["ticket"], KINDS["project"]]
    cond = [{"field_key": "category", "operator": "in", "value": ["fault"]}]
    assert c.clean_conditions(cond, both, all_kinds=False)
    with pytest.raises(c.ConditionError):
        c.clean_conditions(cond, both, all_kinds=True)
    _, results = c.judge_all(cond, KINDS["project"], {})
    assert results == ["undeclared"]


def test_stored_condition_that_cannot_be_read_is_invalid() -> None:
    declared = KINDS["ticket"]
    assert c.judge({"field_key": "channel"}, declared, {}) == "invalid"
    assert (
        c.judge({"field_key": "tags", "operator": "equals", "value": "a"}, declared, {})
        == "invalid"
    )


@pytest.mark.parametrize(
    "case", [x for x in MINE if x["kind"] == "match"], ids=lambda x: x["id"]
)
def test_match_cases_through_the_engine(case: dict) -> None:
    import uuid
    from datetime import UTC, datetime

    from dotmac_workforce import RuleRequest, RuleView, SubjectKind, engine

    now = datetime(2026, 1, 1, tzinfo=UTC)
    kind = SubjectKind(
        case["subject_type"], facts=tuple(KINDS[case["subject_type"]].values())
    )
    rule = RuleView(
        uuid.uuid4(),
        "r",
        (),
        0,
        tuple(case["conditions"]),
        None,
        "team_only",
        False,
        False,
        None,
        True,
        1,
        None,
        (),
        now,
    )
    request = RuleRequest(kind.code, "x", case["facts"], None, (), frozenset(), now)
    ok, why, entries = engine.match(rule, request, kind)
    assert ok is case["expect"]["matched"]
    assert [e["result"] for e in entries] == case["expect"]["results"]
    assert why == "matched" or why.startswith("condition:")
