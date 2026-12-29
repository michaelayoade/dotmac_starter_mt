"""Somebody who is leaving does not hold a step about themselves that nobody
gave them. Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_projects import steps
from dotmac_projects.contracts import Doer

LEAVER, OTHER, MANAGER = uuid4(), uuid4(), uuid4()


def _who(step: SimpleNamespace, manager=MANAGER):  # type: ignore[no-untyped-def]
    project = SimpleNamespace(owner_id=manager, about_id=LEAVER, tenant_id=uuid4())
    return steps.who_does(None, project, step)  # type: ignore[arg-type]


def test_a_named_step_of_the_leavers_goes_to_the_manager() -> None:
    named = SimpleNamespace(doer=Doer.NAMED.value, assignee_id=LEAVER)
    assert _who(named)[0] == MANAGER
    who, _, why = _who(named, manager=None)
    assert who is None and why


def test_a_role_step_goes_to_another_holder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(steps, "holders", lambda *_: [LEAVER, OTHER])
    step = SimpleNamespace(doer=Doer.ROLE.value, doer_role="it", assignee_id=None)
    assert _who(step) == (OTHER, (), None)
