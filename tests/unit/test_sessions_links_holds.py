"""Idle end, renewal, holds and one-time links, on the kernel's own functions."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_kernel import access_holds, one_time_links, portal_auth, sessions
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.models import (
    AuthSession,
    Party,
    PartyRoleGrant,
    PartyType,
    PortalAccess,
    Role,
    Tenant,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    PermissionSpec,
    install_permissions,
)
from sqlalchemy.orm import Session

from tests.process_catalogues import restored_process_catalogues


@pytest.fixture(autouse=True)
def _catalogues() -> Iterator[None]:
    managing = ModuleManifest(
        code="probe",
        version="1",
        permissions=(PermissionSpec("probe.people.manage", sensitive=True),),
    )
    with restored_process_catalogues():
        install_audit_actions(AuditActionRegistry.from_manifests(()))
        install_permissions(PermissionCatalogue.from_manifests([managing]))
        yield


def _person(db: Session, tenant: Tenant, *, admin: bool = False) -> UUID:
    party = Party(
        tenant_id=tenant.id, party_type=PartyType.person, display_name="Test Person"
    )
    db.add(party)
    db.flush()
    if admin:
        role = db.query(Role).filter_by(tenant_id=tenant.id, slug="admin").first()
        if role is None:
            role = Role(tenant_id=tenant.id, slug="admin", name="Admin")
            db.add(role)
            db.flush()
        db.add(PartyRoleGrant(tenant_id=tenant.id, party_id=party.id, role_id=role.id))
        db.flush()
    return party.id


def _session(db: Session, tenant: Tenant, party: UUID) -> str:
    token, values = sessions.new_session(db, tenant_id=tenant.id, party_id=party)
    db.add(AuthSession(**values))
    db.flush()
    return token


def test_an_idle_session_is_no_session(db: Session, tenant_row: Tenant) -> None:
    token = _session(db, tenant_row, _person(db, tenant_row))
    row = sessions.find(db, tenant_id=tenant_row.id, token=token)
    assert row is not None
    row.idle_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    db.flush()
    assert sessions.find(db, tenant_id=tenant_row.id, token=token) is None


def test_renewal_changes_the_token_and_keeps_the_end(
    db: Session, tenant_row: Tenant
) -> None:
    token = _session(db, tenant_row, _person(db, tenant_row))
    before = sessions.find(db, tenant_id=tenant_row.id, token=token).expires_at
    renewed = sessions.renew(db, tenant_id=tenant_row.id, token=token)
    assert renewed is not None and renewed[0] != token
    assert renewed[1] == sessions.aware(before)
    # Within the grace the replaced token still works, and renews nothing.
    assert sessions.find(db, tenant_id=tenant_row.id, token=token) is not None
    assert sessions.renew(db, tenant_id=tenant_row.id, token=token) is None


def test_withdrawing_one_leaves_the_other(db: Session, tenant_row: Tenant) -> None:
    party = _person(db, tenant_row)
    first, second = (_session(db, tenant_row, party) for _ in range(2))
    row = sessions.find(db, tenant_id=tenant_row.id, token=first)
    assert (
        sessions.end_sessions(
            db,
            tenant_id=tenant_row.id,
            party_id=party,
            reason="withdrawn",
            session_id=row.id,
        )
        == 1
    )
    assert sessions.find(db, tenant_id=tenant_row.id, token=first) is None
    assert sessions.find(db, tenant_id=tenant_row.id, token=second) is not None


def test_the_last_administrator_is_never_held(db: Session, tenant_row: Tenant) -> None:
    first = _person(db, tenant_row, admin=True)
    with pytest.raises(access_holds.HoldRefused):
        access_holds.place(
            db,
            tenant_id=tenant_row.id,
            party_id=first,
            read_only=False,
            reason="test",
            actor_party_id=None,
        )
    second = _person(db, tenant_row, admin=True)
    access_holds.place(
        db,
        tenant_id=tenant_row.id,
        party_id=first,
        read_only=False,
        reason="test",
        actor_party_id=second,
    )
    assert access_holds.current(db, tenant_row.id, first) is not None


def test_a_link_works_once_and_a_newer_one_replaces_it(
    db: Session, tenant_row: Tenant
) -> None:
    party = _person(db, tenant_row)

    def issue() -> str:
        return one_time_links.issue(
            db,
            tenant_id=tenant_row.id,
            party_id=party,
            purpose=one_time_links.PASSWORD_RESET,
        )

    old, new = issue(), issue()
    assert one_time_links.redeem(db, tenant_id=tenant_row.id, token=old) is None
    assert one_time_links.redeem(db, tenant_id=tenant_row.id, token=new) == (
        party,
        one_time_links.PASSWORD_RESET,
    )
    assert one_time_links.redeem(db, tenant_id=tenant_row.id, token=new) is None


def test_merged_people_end_with_one_portal_sign_in_each(
    db: Session, tenant_row: Tenant
) -> None:
    kept, dropped = _person(db, tenant_row), _person(db, tenant_row)

    def give(party: UUID, audience: str, email: str) -> PortalAccess:
        return portal_auth.give_access(
            db,
            tenant_id=tenant_row.id,
            audience=audience,
            party_id=party,
            email=email,
        )

    own = give(kept, "customer", "kept@example.test")
    other = give(dropped, "customer", "other@example.test")
    lacked = give(dropped, "reseller", "other@example.test")
    ended = give(dropped, "installer", "other@example.test")
    portal_auth.withdraw_access(db, own)
    portal_auth.withdraw_access(db, ended)
    ids = {"tenant_id": tenant_row.id, "keep_id": kept, "drop_id": dropped}
    # a withdrawn sign-in of the kept person is no sign-in
    assert portal_auth.access_lacked(db, **ids) == ["customer", "reseller"]

    changed = portal_auth.merge_access(db, **ids)

    # The kept person's own sign-in stands as it was; no working one is added.
    assert (own.party_id, own.is_active) == (kept, False)
    assert (other.party_id, other.is_active) == (dropped, False)
    assert (lacked.party_id, lacked.is_active) == (dropped, True)
    assert (ended.party_id, ended.is_active) == (kept, False)
    assert changed["moved public.portal_accesses.party_id"] == [str(ended.id)]
    assert changed["withdrawn public.portal_accesses"] == [str(other.id)]
