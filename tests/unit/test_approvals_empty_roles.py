"""A role that approves and nobody holds is said, never passed over."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_approvals import processes
from dotmac_approvals import role_health as health
from dotmac_approvals.process_contracts import StepKind, WhoKind
from dotmac_kernel.testing.stand_ins import stand_in


def test_a_step_of_an_empty_role_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        processes, "_able", stand_in(processes._able, lambda *a: frozenset())
    )
    step = SimpleNamespace(kind=StepKind.TASK, position=1)
    people = SimpleNamespace(role_members=lambda role: frozenset())
    count, why = processes._reachable(
        None,
        None,
        step,
        [{"kind": WhoKind.ROLE, "ref": "head_of_finance"}],
        None,
        people,
    )
    assert (count, why) == (0, "Nobody holds the role head_of_finance.")


@pytest.mark.parametrize(
    ("switched_on", "open_run", "counted"),
    [(True, None, True), (False, None, False), (False, "a run", True)],
)
def test_the_health_page_counts_such_roles(
    monkeypatch: pytest.MonkeyPatch,
    switched_on: bool,
    open_run: str | None,
    counted: bool,
) -> None:
    who = SimpleNamespace(kind=WhoKind.ROLE, ref="head_of_finance")
    definition = SimpleNamespace(routes=(((SimpleNamespace(who=(who,)),), False),))
    process = SimpleNamespace(declaration=SimpleNamespace(code="x"))
    monkeypatch.setattr(health, "registered_processes", lambda: {"x": process})
    monkeypatch.setattr(
        health,
        "get_definition",
        stand_in(health.get_definition, lambda *a, **k: (1, definition)),
    )
    monkeypatch.setattr(
        health,
        "get_settings",
        stand_in(
            health.get_settings,
            lambda *a, **k: SimpleNamespace(approval_required=switched_on),
        ),
    )
    monkeypatch.setattr(
        health,
        "KernelPeople",
        lambda db, tenant: SimpleNamespace(role_members=lambda role: None),
    )
    named = [("head_of_finance", "Head of finance")]
    db = SimpleNamespace(
        execute=lambda query: SimpleNamespace(all=lambda: named),
        scalar=lambda query: open_run,
        scalars=lambda query: [],
    )
    lines = health._empty_roles(SimpleNamespace(db=db, tenant_id=uuid4()))
    assert ("Head of finance" in str(lines[0])) is counted


def test_a_waiting_step_counts_the_roles_it_started_with(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D-1027: the newest version no longer names the role a run waits on."""
    monkeypatch.setattr(health, "registered_processes", lambda: {})
    monkeypatch.setattr(
        health,
        "KernelPeople",
        lambda db, tenant: SimpleNamespace(role_members=lambda role: None),
    )
    waiting = [
        [{"kind": "role", "ref": "old_approvers"}, {"kind": "person", "ref": "p"}]
    ]
    db = SimpleNamespace(
        scalars=lambda query: waiting,
        execute=lambda query: SimpleNamespace(all=lambda: []),
    )
    lines = health._empty_roles(SimpleNamespace(db=db, tenant_id=uuid4()))
    assert "1: old_approvers" in str(lines[0])
