"""Give Staff on "Sign-ins without Staff" asks the own code, one person at a
time (D-787). Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import list_action
from dotmac_kernel.confirm_self import Confirmed
from dotmac_kernel.lists import ACTION_WORDS, ActionRefused
from dotmac_kernel.models import (
    AuditEvent,
    Party,
    PartyType,
    Tenant,
    UserCredential,
)
from dotmac_staff_workspace.access import without_staff_list
from sqlalchemy.orm import Session

_GIVE = without_staff_list.LIST_SPEC.actions[0]


def test_one_person_at_a_time_and_never_many_rows() -> None:
    assert _GIVE.code == "give_staff"
    assert _GIVE.confirm_self and not _GIVE.bulk


def test_nothing_without_the_code_and_with_it_the_history_says_so(
    db: Session, tenant_row: Tenant
) -> None:
    person = Party(
        tenant_id=tenant_row.id,
        party_type=PartyType.person,
        display_name="Signs In",
        email="signs-in@example.com",
    )
    db.add(person)
    db.flush()
    db.add(
        UserCredential(tenant_id=tenant_row.id, party_id=person.id, password_hash="x")
    )
    db.flush()
    ctx = SimpleNamespace(db=db, tenant_id=tenant_row.id, actor_id=str(uuid4()))
    target = SimpleNamespace(
        action=_GIVE,
        record_id=str(person.id),
        current=without_staff_list.LIST_SPEC.version,
        kind=without_staff_list.LIST,
    )
    given = db.query(AuditEvent).filter_by(
        action="access.staff_given", entity_id=str(person.id)
    )

    with pytest.raises(ActionRefused) as said:
        list_action._call_command(ctx, target, {}, "without", None)
    assert said.value.word == ACTION_WORDS["own_code_needed"]
    assert given.count() == 0

    list_action._call_command(ctx, target, {}, "without", Confirmed(ctx.actor_id))
    assert given.count() == 1
