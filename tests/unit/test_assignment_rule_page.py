"""The page of the assignment rules. Written new, not run."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_workforce import assignment_rules as page
from dotmac_workforce.candidates import WorkforceCandidates
from dotmac_workforce.contracts import (
    DIRECT,
    ROUND_ROBIN,
    TEAM_ONLY,
    SubjectKind,
)
from dotmac_workforce.manifest import module

_KIND = SubjectKind(
    "work_orders.visit",
    facts=(),
    single_roles=frozenset({"installer"}),
    roles=frozenset({"installer"}),
)


def test_the_rules_have_a_page_with_new_and_no_edit_form() -> None:
    declared = next(r for r in module.records if r.kind == "assignment_rule")
    assert declared is not None
    codes = {action.code for action in page.ACTIONS}
    assert codes >= {"change", "stop", "use_again", "switch", "try"}


@pytest.mark.parametrize("how", [TEAM_ONLY, ROUND_ROBIN])
def test_a_way_that_chooses_from_a_team_needs_one(
    monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    monkeypatch.setattr(page, "_teams", lambda ctx: [])
    with pytest.raises(ConflictError):
        page._who(SimpleNamespace(), _KIND, how, "", "")  # type: ignore[arg-type]


def test_a_rule_for_one_person_takes_the_part_only_one_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    person = uuid4()
    monkeypatch.setattr(page, "_teams", lambda ctx: [])
    monkeypatch.setattr(page, "_people", lambda ctx: [(str(person), "Ada")])
    team, people, role = page._who(
        SimpleNamespace(),
        _KIND,
        DIRECT,
        "",
        str(person),  # type: ignore[arg-type]
    )
    assert team is None and role == "installer"
    assert [p.person_id for p in people] == [person]
    with pytest.raises(ConflictError):
        page._who(SimpleNamespace(), _KIND, DIRECT, "", str(uuid4()))  # type: ignore[arg-type]


def test_a_named_person_who_is_away_is_passed_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    away, here, left = uuid4(), uuid4(), uuid4()
    port = WorkforceCandidates(
        left=lambda db, scope, ids: [left], at=datetime(2026, 1, 5, tzinfo=UTC)
    )
    monkeypatch.setattr(port, "_away", lambda db, scope, moment: {str(away)})
    said: list[UUID] = list(
        port.departed(None, None, [away, here, left])  # type: ignore[arg-type]
    )
    assert sorted(said, key=str) == sorted([away, left], key=str)


def test_a_condition_of_another_kind_of_work_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rule: Any = SimpleNamespace(subject_types=(_KIND.code,), conditions=())
    monkeypatch.setattr(page, "_rule", lambda ctx, record: rule)
    monkeypatch.setattr(page, "subject_kind", lambda code: _KIND)
    with pytest.raises(ConflictError):
        page.add_condition(
            SimpleNamespace(),  # type: ignore[arg-type]
            str(uuid4()),
            {"fact": "ticketing.ticket:priority", "operator": "equals"},
        )


def test_switching_on_asks_for_nothing_the_rules_would_not_read() -> None:
    """No box for facts to choose again on: as tickets start, every change staff
    make chooses again, and the question says so."""
    switch = next(action for action in page.ACTIONS if action.code == "switch")
    assert [field.name for field in switch.ask] == ["on", "apply", "most_open"]
