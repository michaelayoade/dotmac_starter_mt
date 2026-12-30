""" "Close all held" with one passed over writes its history line through the
real writer and closes the others (D-1905). Written new, not run."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.models import AuditEvent, Tenant
from dotmac_staff_workspace.staff_feed import actions
from sqlalchemy.orm import Session


def test_one_passed_over_is_recorded_and_the_other_closed(
    db: Session, tenant_row: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    passed, closing = (
        SimpleNamespace(
            installation_id=uuid4(),
            user_party_id=uuid4(),
            other_id="their-id",
            last_day=date(2030, 1, 9),
            held_at=date(2030, 1, 10),
        )
        for _ in range(2)
    )
    closed: list[object] = []
    replaced = {
        "_all_held": lambda _: [passed, closing],
        "_passed_over": lambda _, o: actions._NOT_YOURS if o is passed else None,
        "_close_one": lambda _, o: closed.append(o),
        "confirm_worked": lambda: None,
        "conflict_savepoint": lambda _: nullcontext(),
    }
    for name, value in replaced.items():
        monkeypatch.setattr(actions, name, value)
    ctx = SimpleNamespace(db=db, tenant_id=tenant_row.id, actor_id=str(uuid4()))

    actions.close_all_held(ctx, uuid4(), {})

    assert closed == [closing]
    written = db.query(AuditEvent).filter_by(
        action="access_admin.staff_offer.passed_over"
    )
    assert [line.entity_id for line in written] == [str(passed.user_party_id)]
