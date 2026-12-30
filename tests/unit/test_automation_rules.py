"""What a rule's conditions mean, and what no definition may open to a rule."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest
from dotmac_kernel.doctype import KindError, action
from dotmac_workflow_runtime import automations
from dotmac_workflow_runtime.automations import met

ROW = {"name": "Made Up", "stage": "open", "due": date(2030, 1, 2), "size": 5}


@pytest.mark.parametrize(
    ("field", "op", "value", "holds"),
    [
        ("name", "is", "made up", True),
        ("stage", "is_not", "open", False),
        ("name", "contains", "up", True),
        ("due", "greater", "2030-01-01", True),
        ("size", "less", "5", False),
        ("size", "greater", "many", False),
        ("missing", "empty", "", False),
    ],
)
def test_a_condition(field: str, op: str, value: str, holds: bool) -> None:
    assert met(ROW, [{"field": field, "op": op, "value": value}]) is holds


def test_an_action_is_closed_to_rules_unless_the_definition_says() -> None:
    plain = action("send", "Send", right="zz.send", from_states=["draft"])
    assert not plain.by_rule
    with pytest.raises(KindError):
        action(
            "fill",
            "Fill",
            right="zz.fill",
            from_states=["draft"],
            sets=["name"],
            by_rule=True,
        )


def test_a_step_of_the_job_is_not_listed_as_withheld_from_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    by_job = SimpleNamespace(
        code="set_active", label="Set active", right="r", job_only=True
    )
    by_person = SimpleNamespace(
        code="suspend", label="Suspend", right="r", job_only=False
    )
    lifecycle = SimpleNamespace(actions=(by_job, by_person))
    item = SimpleNamespace(
        model=SimpleNamespace(__kind__=SimpleNamespace(lifecycle=lifecycle))
    )
    monkeypatch.setattr(automations, "actions_offered", lambda *_: {})
    monkeypatch.setattr(automations, "_why_not", lambda *_: "Needs a person")
    said = automations.actions_withheld(SimpleNamespace(can=lambda _: True), item)
    assert [one["label"] for one in said] == ["Suspend"]
