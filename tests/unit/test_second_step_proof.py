"""Setting up a second step asks more than the password, the owner is told, and
a sign-in's address moves only by its own change. Written new, not run."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_kernel import (
    account_notices,
    channels,
    one_time_links,
    portal_auth,
    portal_second_factor,
    second_factor,
)
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.models import Party, PartyType, SecondStepTicket, Tenant
from dotmac_people import job_roles, manifest
from sqlalchemy.orm import Session

from tests.process_catalogues import restored_process_catalogues

_OWN = "owner@example.test"


@pytest.fixture(autouse=True)
def _catalogues() -> Iterator[None]:
    with restored_process_catalogues():
        install_audit_actions(AuditActionRegistry.from_manifests(()))
        yield


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """What would be queued; nothing is. Sealing is stood in."""
    queued: list[dict] = []
    for module in (second_factor, account_notices, portal_second_factor, portal_auth):
        monkeypatch.setattr(
            module, "create_dispatch", lambda db, tenant, **how: queued.append(how)
        )
    for name in ("seal_person_secret", "open_person_secret"):
        monkeypatch.setattr(account_notices, name, lambda value, **_: value)
    return queued


def _person(db: Session, tenant: Tenant) -> UUID:
    party = Party(
        tenant_id=tenant.id,
        party_type=PartyType.person,
        display_name="Test Person",
        email=_OWN,
    )
    db.add(party)
    db.flush()
    return party.id


def _prove(db: Session, tenant: Tenant, party: UUID) -> None:
    link = one_time_links.issue(
        db, tenant_id=tenant.id, party_id=party, purpose=one_time_links.INVITATION
    )
    assert one_time_links.redeem(db, tenant_id=tenant.id, token=link)


def _mail(db: Session, tenant: Tenant, party: UUID) -> None:
    second_factor.mail_code(db, tenant_id=tenant.id, party_id=party)


def _moved(db: Session, tenant: Tenant, party: UUID, old: str) -> None:
    account_notices.address_gone(
        db,
        tenant_id=tenant.id,
        party_id=party,
        channel="email",
        old=old,
        signs_in=True,
    )


def test_the_code_goes_to_the_proved_sign_in_address_once(
    db: Session, tenant_row: Tenant, sent: list[dict]
) -> None:
    party = _person(db, tenant_row)
    _mail(db, tenant_row, party)
    assert sent == []  # never proved
    _prove(db, tenant_row, party)
    _mail(db, tenant_row, party)
    _mail(db, tenant_row, party)
    assert [one["address"] for one in sent] == [_OWN]
    assert "http" not in sent[0]["text"]
    found = second_factor.ticket(
        db,
        tenant_id=tenant_row.id,
        value=sent[0]["secret"],
        kinds=(
            second_factor.Ticket.ENROLMENT_CODE,
            second_factor.Ticket.MAILED_CODE,
        ),
    )
    assert found is not None and found.party_id == party


def test_no_code_to_a_changed_address_or_without_mail(
    db: Session,
    tenant_row: Tenant,
    sent: list[dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    party = _person(db, tenant_row)
    _prove(db, tenant_row, party)
    monkeypatch.setattr(channels, "connections_known", lambda: True)
    monkeypatch.setattr(channels, "offered", lambda *_: [])
    _mail(db, tenant_row, party)
    monkeypatch.setattr(channels, "connections_known", lambda: False)
    _moved(db, tenant_row, party, "before@example.test")
    _mail(db, tenant_row, party)
    assert sent == []


def test_every_address_hears_of_a_step_without_a_link(
    db: Session, tenant_row: Tenant, sent: list[dict]
) -> None:
    party = _person(db, tenant_row)
    _moved(db, tenant_row, party, "before@example.test")
    account_notices.tell(db, tenant_row.id, party, "taken_off")
    assert {one["address"] for one in sent} == {_OWN, "before@example.test"}
    assert all("http" not in one["text"] and "secret" not in one for one in sent)


def test_a_reset_tells_only_of_a_step_that_was_there(
    db: Session, tenant_row: Tenant, sent: list[dict]
) -> None:
    party = _person(db, tenant_row)
    _moved(db, tenant_row, party, "before@example.test")
    second_factor.reset(db, tenant_id=tenant_row.id, party_id=party)
    assert sent == []
    kept = db.query(SecondStepTicket).filter_by(kind=account_notices.OLD_ADDRESS)
    assert kept.count() == 1


def test_a_portal_sign_in_moves_only_when_asked_to(
    db: Session, tenant_row: Tenant, sent: list[dict]
) -> None:
    party = _person(db, tenant_row)
    give = {"tenant_id": tenant_row.id, "audience": "reseller", "party_id": party}
    portal_auth.give_access(db, email=_OWN, **give)
    with pytest.raises(portal_auth.OtherAddress):
        portal_auth.give_access(db, email="other@example.test", **give)
    assert sent == []
    access = portal_auth.give_access(db, email="other@example.test", move=True, **give)
    assert access.password_hash is None
    assert _OWN in {one["address"] for one in sent}


def test_a_portal_step_needs_the_second_proof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = SimpleNamespace(confirmed_at=None, code_hash=None, code_expires_at=None)
    monkeypatch.setattr(portal_second_factor, "_made", lambda *_: row)
    monkeypatch.setattr(portal_second_factor, "_count", lambda *_: True)
    monkeypatch.setattr(portal_second_factor, "_totp_step", lambda *_: 1)
    monkeypatch.setattr(portal_second_factor, "_take_mailed", lambda *_: False)
    assert (
        portal_second_factor.confirm(
            None, SimpleNamespace(), code="123456", enrolment_code=""
        )
        is None
    )
    assert row.confirmed_at is None


def test_set_up_account_asks_the_own_code_and_opening_it_runs_nothing() -> None:
    [action] = job_roles.ACTIONS
    assert action.spec["confirm_self"] is True
    assert action.spec["works_out"] is None  # the form only shows; one press


def test_inviting_a_colleague_asks_the_own_code() -> None:
    [invite] = [one for one in manifest._EMPLOYEE_ACTIONS if one.code == "invite"]
    assert invite.spec["confirm_self"] is True


def test_a_sign_in_that_needs_the_step_is_mailed_nothing() -> None:
    import inspect

    from dotmac_staff_workspace.signin import service

    # with the mailbox alone nobody sets up a step the account must have
    assert "mail_code" not in inspect.getsource(service.pending_sign_in)
