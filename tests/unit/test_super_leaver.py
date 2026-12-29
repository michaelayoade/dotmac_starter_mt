"""A Super administrator leaves: sign-in ends, the role stays and waits for
another Super administrator."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel import role_rights
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.permissions import SUPER_ROLE
from dotmac_people import people_leaver
from dotmac_staff_workspace.access import service
from sqlalchemy.orm import Session

from tests.unit.test_role_rights import _catalogues, _person

__all__ = ["_catalogues"]


def test_a_super_leavers_sign_in_ends_and_the_role_waits(
    db: Session, tenant_row: Tenant, _catalogues: Iterator[None]
) -> None:
    leaver = _person(db, tenant_row, SUPER_ROLE)
    boss = _person(db, tenant_row, SUPER_ROLE)

    service.end_sign_in(
        db, tenant_row, db.get(Party, boss), party_id=leaver, deactivate=True
    )

    assert not db.get(Party, leaver).is_active
    assert role_rights.has_super_role(db, tenant_row.id, leaver)
    assert role_rights.take_staff(
        db, tenant_id=tenant_row.id, party_id=leaver, why="left", actor_party_id=boss
    )
    assert not role_rights.has_super_role(db, tenant_row.id, leaver)


def test_the_only_administrators_sign_in_is_kept(
    db: Session, tenant_row: Tenant, _catalogues: Iterator[None]
) -> None:
    only = _person(db, tenant_row, SUPER_ROLE)
    other = _person(db, tenant_row)

    with pytest.raises(ConflictError):  # the road fails and is tried again
        service.end_sign_in(
            db, tenant_row, db.get(Party, other), party_id=only, deactivate=True
        )
    assert db.get(Party, only).is_active


def test_a_super_leaver_with_no_password_is_switched_off_too(
    db: Session,
    tenant_row: Tenant,
    _catalogues: Iterator[None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(people_leaver, "_stuck", lambda *a: None)
    leaver = _person(db, tenant_row, SUPER_ROLE)
    boss = _person(db, tenant_row, SUPER_ROLE)

    people_leaver._close(db, tenant_row.id, boss, leaver)

    assert not db.get(Party, leaver).is_active
