"""Staff sign-in through another provider: one case for each road an attacker or
an accident takes (the reading of 27 December). The provider is a stand-in."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import external_sign_in, staff_sign_in
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.external_identity import (
    bind_external_identity,
    finalize_external_login,
)
from dotmac_kernel.models import (
    AuthSession,
    ExternalSignInState,
    Party,
    PartyPerson,
    PartyRoleGrant,
    PartyType,
    StaffSignInConnection,
    Tenant,
)
from dotmac_staff_workspace.access import outside_pages
from dotmac_staff_workspace.access import people as access_people
from dotmac_staff_workspace.signin import service
from sqlalchemy import select
from sqlalchemy.orm import Session

CODE, ISSUER, SUBJECT = "connection-one", "https://idp.example.com", "subject-1"


def _person(db: Session, tenant: Tenant, email: str) -> Party:
    party = Party(
        tenant_id=tenant.id,
        party_type=PartyType.person,
        display_name=email,
        email=email,
    )
    db.add(party)
    db.flush()
    db.add(PartyPerson(party_id=party.id, first_name="Test", last_name="User"))
    db.flush()
    return party


def _on(db: Session, tenant: Tenant, code: str = CODE, **claim) -> None:
    db.add(StaffSignInConnection(tenant_id=tenant.id, code=code, is_on=True, **claim))
    db.flush()


def _link(db: Session, tenant: Tenant, party: Party, subject: str = SUBJECT):
    return bind_external_identity(
        db,
        tenant=tenant,
        party=party,
        provider_binding=CODE,
        issuer=ISSUER,
        subject=subject,
        bound_by=str(party.id),
        reason="linked by the person",
    )


def _login(db: Session, tenant: Tenant, issuer: str = ISSUER):
    return finalize_external_login(
        db,
        tenant=tenant,
        provider_binding=CODE,
        issuer=issuer,
        subject=SUBJECT,
    )


class _Source:
    def codes(self, db, tenant_id):
        return {CODE: "Company sign-in"}

    def client(self, db, tenant_id, code, redirect_uri):
        return SimpleNamespace(
            complete_login=lambda **answer: SimpleNamespace(
                issuer=ISSUER, subject=SUBJECT, claims={"name": "Ada"}
            )
        )


def _request(state: str):
    return SimpleNamespace(
        cookies={external_sign_in.STATE_COOKIE: f"{CODE}:{state}"},
        base_url="https://app.example.com/",
    )


def _waiting(db: Session, tenant: Tenant, purpose: str, party_id=None, session=None):
    state = str(uuid4())
    db.add(
        ExternalSignInState(
            tenant_id=tenant.id,
            state_id=state,
            nonce="n",
            code_verifier_secret_sealed="v",
            redirect_uri="https://app.example.com/login",
            return_to="/",
            issued_at=0,
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
            purpose=purpose,
            party_id=party_id,
            session_id=session,
            connection_code=CODE,
        )
    )
    db.flush()
    return state


def test_a_link_answered_in_another_session_is_refused_and_signs_nobody_in(
    db: Session, tenant_row: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(external_sign_in, "_sources", {"staff": _Source()})
    _on(db, tenant_row)
    mine, theirs, session = uuid4(), uuid4(), uuid4()
    state = _waiting(db, tenant_row, "link", mine, session)
    given = {"code": "c", "state": state, "path": "/login"}

    assert not external_sign_in.hold_for_confirmation(
        _request(state),
        db,
        tenant_row,
        party_id=theirs,
        session_id=uuid4(),
        **given,
    )
    # and the sign-in road never takes a link's answer
    assert (
        external_sign_in.finish(
            _request(state), db, tenant_row, audience="staff", **given
        )
        is None
    )


def test_a_password_or_a_session_alone_links_nothing() -> None:
    import inspect

    source = inspect.getsource(outside_pages.confirm)
    assert source.index("own_code.refusal") < source.index("bind_external_identity")
    assert "verify_password" not in source


def test_another_account_with_the_same_address_is_nobody(
    db: Session, tenant_row: Tenant
) -> None:
    party = _person(db, tenant_row, "ada@example.com")
    _link(db, tenant_row, party, subject="an-earlier-account")
    assert _login(db, tenant_row) is None


def test_one_outside_account_is_never_two_people(
    db: Session, tenant_row: Tenant
) -> None:
    _link(db, tenant_row, _person(db, tenant_row, "ada@example.com"))
    with pytest.raises(ConflictError):
        _link(db, tenant_row, _person(db, tenant_row, "bola@example.com"))


def test_leaving_puts_the_link_off_until_the_person_links_again(
    db: Session, tenant_row: Tenant
) -> None:
    party = _person(db, tenant_row, "ada@example.com")
    _on(db, tenant_row)
    _link(db, tenant_row, party)
    access_people.end_access(db, tenant_id=tenant_row.id, party_id=party.id)
    assert _login(db, tenant_row) is None
    assert staff_sign_in.links(db, tenant_row.id, party_id=party.id) == []


def test_a_wrong_link_can_be_replaced_and_the_old_row_stays(
    db: Session, tenant_row: Tenant
) -> None:
    party = _person(db, tenant_row, "ada@example.com")
    first = _link(db, tenant_row, party, subject="wrong")
    _on(db, tenant_row)
    staff_sign_in.unlink(db, tenant_row, first)
    assert _link(db, tenant_row, party).id != first.id
    assert staff_sign_in.links_ever(db, tenant_row.id, CODE)


def test_the_provider_alone_never_gets_anybody_in(
    db: Session, tenant_row: Tenant
) -> None:
    party = _person(db, tenant_row, "ada@example.com")
    _on(db, tenant_row)
    link = _link(db, tenant_row, party)
    result = service.proven_sign_in(
        db, tenant_row, party.id, binding_id=link.id, admission_permission=None
    )
    assert isinstance(result, service.SecondStep)
    assert result.binding_id == link.id
    assert db.scalars(select(AuthSession)).all() == []
    # and it gives no role: a Staff role taken away stays away
    assert db.scalars(select(PartyRoleGrant)).all() == []


def test_a_changed_provider_address_opens_nothing(
    db: Session, tenant_row: Tenant
) -> None:
    _link(db, tenant_row, _person(db, tenant_row, "ada@example.com"))
    assert _login(db, tenant_row, issuer="https://other.example.com") is None


def test_putting_a_connection_off_ends_its_sessions_and_no_password_session(
    db: Session, tenant_row: Tenant
) -> None:
    party = _person(db, tenant_row, "ada@example.com")
    _on(db, tenant_row)
    link = _link(db, tenant_row, party)
    service._insert_session(
        db, tenant_row, party.id, service.Evidence(), binding_id=link.id
    )
    service._insert_session(db, tenant_row, party.id, service.Evidence())

    staff_sign_in.stop(db, tenant_row, CODE, by=party.id)

    rows = {
        row.began: row.revoked_at for row in db.scalars(select(AuthSession).limit(5))
    }
    assert rows["outside"] is not None and rows["password"] is None
    assert not staff_sign_in.usable_link(db, tenant_row.id, party.id, link.id)


def test_only_a_super_administrator_switches_a_connection_on() -> None:
    import inspect

    source = inspect.getsource(outside_pages.switch_on)
    assert source.index("has_super_role") < source.index("row.is_on")


def test_only_staff_may_sign_in_through_a_provider() -> None:
    with pytest.raises(ValueError):
        external_sign_in.install_sign_in_providers({"customer": _Source()})


def test_who_has_signed_in_through_the_new_one_counts_sessions(
    db: Session, tenant_row: Tenant
) -> None:
    linked = _person(db, tenant_row, "ada@example.com")
    typed = _person(db, tenant_row, "bola@example.com")
    nobody = _person(db, tenant_row, "chi@example.com")
    _on(db, tenant_row)
    _link(db, tenant_row, linked)
    service._insert_session(db, tenant_row, typed.id, service.Evidence())
    staff = [(linked.id, "Ada"), (typed.id, "Bola"), (nobody.id, "Chi")]

    ready = staff_sign_in.readiness(db, tenant_row.id, "old-connection", staff)

    # a link alone is not a sign-in
    assert ready == staff_sign_in.Readiness((), ("Bola",), ("Ada", "Chi"))
