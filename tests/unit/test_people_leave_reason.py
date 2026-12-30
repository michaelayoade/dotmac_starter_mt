"""Why somebody asked for leave is for them and whoever decides. Not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_people import leave_steps

_PERSON, _ASKED, _OTHER = uuid4(), uuid4(), uuid4()


@pytest.mark.parametrize(
    "actor,decides,sees",
    [
        (_PERSON, False, True),
        (_ASKED, False, True),
        (_OTHER, True, True),
        (_OTHER, False, False),
    ],
)
def test_who_reads_the_reason(monkeypatch, actor, decides, sees) -> None:
    tenant = uuid4()
    row = SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant,
        reason="made up",
        asked_party_id=_ASKED,
        created_at=None,
    )
    monkeypatch.setattr(
        leave_steps,
        "_employee",
        lambda db, r: SimpleNamespace(party_id=_PERSON, employee_name="Made Up"),
    )
    monkeypatch.setattr(leave_steps, "_holds", lambda *a: decides)
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda *a: row), tenant_id=tenant, actor_id=str(actor)
    )
    lines = leave_steps.reason_lines(ctx, str(row.id), limit=20, offset=0)
    assert bool(lines) is sees
