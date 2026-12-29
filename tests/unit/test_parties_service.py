"""Unit coverage for `app.features.parties.service` (Task 7).

`Party` (`party_type` person|organization) replaced the bare `Person` model
(Task 6); this feature (Task 7) owns its own API shape —
`create_person_party`/`create_organization_party` each write a `Party` +
subtype row atomically via a single flush (no commit — `get_db` owns the
transaction), and `list_parties` filters by `party_type`.

`update_person_party`/`update_organization_party` (Task 5) close the
`display_name` dual-writer SOT gap — coverage below proves: display_name
recompute on update, party_type immutability (NotFoundError on a
type-mismatched party_id), email uniqueness conflict on update, and the
explicit-null guard on the non-nullable subtype fields
(first_name/last_name/legal_name).
"""

from __future__ import annotations

import pytest
from dotmac_kernel import account_notices, one_time_links
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.models import (
    AuditEvent,
    Party,
    PartyRoleGrant,
    PartyType,
    Role,
    Tenant,
)
from dotmac_kernel.permissions import SUPER_ROLE
from dotmac_staff_workspace.access import own_code
from sqlalchemy.orm import Session

from app.features.parties import service as parties_service
from app.features.parties.schemas import (
    OrganizationPartyCreate,
    OrganizationPartyUpdate,
    PersonPartyCreate,
    PersonPartyUpdate,
)
from tests.own_code_stand_in import stand_in


def test_create_person_party_creates_party_and_subtype_row(
    db: Session, tenant_row: Tenant
) -> None:
    party = parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(
            email="ada@example.com", first_name="Ada", last_name="Lovelace"
        ),
    )

    assert party.party_type == PartyType.person
    assert party.tenant_id == tenant_row.id
    assert party.email == "ada@example.com"
    assert party.display_name == "Ada Lovelace"
    assert party.person_profile is not None
    assert party.person_profile.first_name == "Ada"
    assert party.person_profile.last_name == "Lovelace"
    assert party.organization_profile is None


def test_create_person_party_is_flush_only_rollback_discards_it(
    db: Session, tenant_row: Tenant
) -> None:
    """Carry-over atomicity item: the create paths flush, they never commit —
    `get_db` owns the commit. Proven here by rolling back after the call and
    confirming nothing persisted.
    """
    party = parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(email="rollback@example.com", first_name="R", last_name="B"),
    )
    party_id = party.id

    db.rollback()

    assert db.get(Party, party_id) is None


def test_create_person_party_duplicate_email_raises_conflict(
    db: Session, tenant_row: Tenant
) -> None:
    parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(email="dup@example.com", first_name="First", last_name="One"),
    )

    with pytest.raises(ConflictError):
        parties_service.create_person_party(
            db,
            tenant_row,
            PersonPartyCreate(
                email="DUP@example.com", first_name="Second", last_name="Two"
            ),
        )


def test_create_person_party_normalizes_email_to_lowercase(
    db: Session, tenant_row: Tenant
) -> None:
    party = parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(
            email="MiXeD@ExAmPlE.com", first_name="Mixed", last_name="Case"
        ),
    )

    assert party.email == "mixed@example.com"


def test_create_organization_party_normalizes_email_to_lowercase(
    db: Session, tenant_row: Tenant
) -> None:
    party = parties_service.create_organization_party(
        db,
        tenant_row,
        OrganizationPartyCreate(
            legal_name="MixedCase Org", email="CoNtAcT@ExAmPlE.com"
        ),
    )

    assert party.email == "contact@example.com"


def test_create_organization_party_creates_party_and_subtype_row(
    db: Session, tenant_row: Tenant
) -> None:
    party = parties_service.create_organization_party(
        db, tenant_row, OrganizationPartyCreate(legal_name="Acme Corp Ltd.")
    )

    assert party.party_type == PartyType.organization
    assert party.tenant_id == tenant_row.id
    assert party.email is None
    assert party.display_name == "Acme Corp Ltd."
    assert party.organization_profile is not None
    assert party.organization_profile.legal_name == "Acme Corp Ltd."
    assert party.person_profile is None


def test_create_organization_party_accepts_optional_email(
    db: Session, tenant_row: Tenant
) -> None:
    party = parties_service.create_organization_party(
        db,
        tenant_row,
        OrganizationPartyCreate(
            legal_name="Widgets Inc", email="contact@widgets.example"
        ),
    )

    assert party.email == "contact@widgets.example"


def test_list_parties_filters_by_party_type(db: Session, tenant_row: Tenant) -> None:
    person = parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(email="person@example.com", first_name="P", last_name="Q"),
    )
    org = parties_service.create_organization_party(
        db, tenant_row, OrganizationPartyCreate(legal_name="Org LLC")
    )

    only_people = parties_service.list_parties(
        db, party_type=PartyType.person, limit=50, offset=0
    )
    assert [p.id for p in only_people] == [person.id]

    only_orgs = parties_service.list_parties(
        db, party_type=PartyType.organization, limit=50, offset=0
    )
    assert [p.id for p in only_orgs] == [org.id]

    everyone = parties_service.list_parties(db, party_type=None, limit=50, offset=0)
    assert {p.id for p in everyone} == {person.id, org.id}


def test_list_parties_paginates(db: Session, tenant_row: Tenant) -> None:
    for i in range(3):
        parties_service.create_person_party(
            db,
            tenant_row,
            PersonPartyCreate(
                email=f"page{i}@example.com", first_name="P", last_name=str(i)
            ),
        )

    page = parties_service.list_parties(db, party_type=None, limit=2, offset=0)
    assert len(page) == 2

    rest = parties_service.list_parties(db, party_type=None, limit=2, offset=2)
    assert len(rest) == 1


def test_get_party_returns_party_with_profile_loaded(
    db: Session, tenant_row: Tenant
) -> None:
    created = parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(email="get@example.com", first_name="G", last_name="E"),
    )

    fetched = parties_service.get_party(db, created.id)

    assert fetched.id == created.id
    assert fetched.person_profile is not None
    assert fetched.person_profile.first_name == "G"


def test_get_party_missing_raises_not_found(db: Session, tenant_row: Tenant) -> None:
    with pytest.raises(NotFoundError):
        parties_service.get_party(db, tenant_row.id)


def test_delete_party_removes_person_party(db: Session, tenant_row: Tenant) -> None:
    party = parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(email="del@example.com", first_name="D", last_name="L"),
    )

    parties_service.delete_party(db, party.id)

    assert db.get(Party, party.id) is None


def test_delete_party_removes_organization_party(
    db: Session, tenant_row: Tenant
) -> None:
    """Unlike the old `/people`-only `delete_person`, `/parties` deletion is not
    restricted to person-type parties — organizations are deletable too.
    """
    party = parties_service.create_organization_party(
        db, tenant_row, OrganizationPartyCreate(legal_name="Deletable Org")
    )

    parties_service.delete_party(db, party.id)

    assert db.get(Party, party.id) is None


def test_search_parties_escapes_like_wildcards(db: Session, tenant_row: Tenant) -> None:
    """Searching "50%" matches only literal "50%", not "50X" patterns."""
    # Create two parties: one with "50%" literally, one with "505"
    p1 = parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(
            email="50percent@example.com", first_name="50%", last_name="Off"
        ),
    )
    parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(email="505@example.com", first_name="505", last_name="Name"),
    )

    # Search for "50%" should match only the literal "50%" party
    results = parties_service.search_parties(
        db, q="50%", party_type=None, limit=50, offset=0
    )
    assert len(results) == 1
    assert results[0].id == p1.id


def test_count_parties_escapes_like_wildcards(db: Session, tenant_row: Tenant) -> None:
    """Count also uses escaped wildcards — should match search result count."""
    parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(
            email="50percent@example.com", first_name="50%", last_name="Off"
        ),
    )
    parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(email="505@example.com", first_name="505", last_name="Name"),
    )

    count = parties_service.count_parties(db, q="50%", party_type=None)
    assert count == 1


# ---------------------------------------------------------------------------
# update_person_party / update_organization_party (Task 5)
# ---------------------------------------------------------------------------


def test_update_person_party_recomputes_display_name(
    db: Session, tenant_row: Tenant
) -> None:
    party = parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(email="ada@example.com", first_name="Ada", last_name="L"),
    )

    updated = parties_service.update_person_party(
        db, party.id, PersonPartyUpdate(last_name="Lovelace")
    )

    assert updated.display_name == "Ada Lovelace"
    assert updated.person_profile.last_name == "Lovelace"
    assert updated.person_profile.first_name == "Ada"  # untouched field preserved


def test_update_person_party_normalizes_email(db: Session, tenant_row: Tenant) -> None:
    party = parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(email="ada@example.com", first_name="Ada", last_name="L"),
    )

    updated = parties_service.update_person_party(
        db, party.id, PersonPartyUpdate(email="MiXeD@ExAmPlE.com")
    )

    assert updated.email == "mixed@example.com"


def test_update_person_party_partial_update_leaves_unset_fields_alone(
    db: Session, tenant_row: Tenant
) -> None:
    party = parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(email="ada@example.com", first_name="Ada", last_name="L"),
    )

    updated = parties_service.update_person_party(db, party.id, PersonPartyUpdate())

    assert updated.person_profile.first_name == "Ada"
    assert updated.person_profile.last_name == "L"
    assert updated.email == "ada@example.com"
    assert updated.display_name == "Ada L"


def test_update_person_party_explicit_null_first_name_raises_bad_request(
    db: Session, tenant_row: Tenant
) -> None:
    party = parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(email="ada@example.com", first_name="Ada", last_name="L"),
    )

    with pytest.raises(BadRequestError):
        parties_service.update_person_party(
            db, party.id, PersonPartyUpdate(first_name=None)
        )


def test_update_person_party_duplicate_email_raises_conflict(
    db: Session, tenant_row: Tenant
) -> None:
    parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(
            email="taken@example.com", first_name="First", last_name="One"
        ),
    )
    party = parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(email="ada@example.com", first_name="Ada", last_name="L"),
    )

    with pytest.raises(ConflictError):
        parties_service.update_person_party(
            db, party.id, PersonPartyUpdate(email="TAKEN@example.com")
        )


def test_update_person_party_on_organization_id_raises_not_found(
    db: Session, tenant_row: Tenant
) -> None:
    org = parties_service.create_organization_party(
        db, tenant_row, OrganizationPartyCreate(legal_name="Acme Corp Ltd.")
    )

    with pytest.raises(NotFoundError):
        parties_service.update_person_party(
            db, org.id, PersonPartyUpdate(first_name="New")
        )


def test_update_organization_party_recomputes_display_name(
    db: Session, tenant_row: Tenant
) -> None:
    org = parties_service.create_organization_party(
        db, tenant_row, OrganizationPartyCreate(legal_name="Acme Corp Ltd.")
    )

    updated = parties_service.update_organization_party(
        db, org.id, OrganizationPartyUpdate(legal_name="Acme Corp International Ltd.")
    )

    assert updated.display_name == "Acme Corp International Ltd."
    assert updated.organization_profile.legal_name == "Acme Corp International Ltd."


def test_update_organization_party_normalizes_email(
    db: Session, tenant_row: Tenant
) -> None:
    org = parties_service.create_organization_party(
        db, tenant_row, OrganizationPartyCreate(legal_name="Acme Corp Ltd.")
    )

    updated = parties_service.update_organization_party(
        db, org.id, OrganizationPartyUpdate(email="CoNtAcT@ExAmPlE.com")
    )

    assert updated.email == "contact@example.com"


def test_update_organization_party_explicit_null_legal_name_raises_bad_request(
    db: Session, tenant_row: Tenant
) -> None:
    org = parties_service.create_organization_party(
        db, tenant_row, OrganizationPartyCreate(legal_name="Acme Corp Ltd.")
    )

    with pytest.raises(BadRequestError):
        parties_service.update_organization_party(
            db, org.id, OrganizationPartyUpdate(legal_name=None)
        )


def test_update_organization_party_duplicate_email_raises_conflict(
    db: Session, tenant_row: Tenant
) -> None:
    parties_service.create_organization_party(
        db,
        tenant_row,
        OrganizationPartyCreate(legal_name="Org One", email="taken@example.com"),
    )
    org = parties_service.create_organization_party(
        db, tenant_row, OrganizationPartyCreate(legal_name="Org Two")
    )

    with pytest.raises(ConflictError):
        parties_service.update_organization_party(
            db, org.id, OrganizationPartyUpdate(email="TAKEN@example.com")
        )


def test_update_organization_party_on_person_id_raises_not_found(
    db: Session, tenant_row: Tenant
) -> None:
    person = parties_service.create_person_party(
        db,
        tenant_row,
        PersonPartyCreate(email="ada@example.com", first_name="Ada", last_name="L"),
    )

    with pytest.raises(NotFoundError):
        parties_service.update_organization_party(
            db, person.id, OrganizationPartyUpdate(legal_name="New Name")
        )


# ── Changing the address somebody signs in with is an act on their account ────


def _person(db: Session, tenant: Tenant, email: str, role: str | None = None):
    party = parties_service.create_person_party(
        db,
        tenant,
        PersonPartyCreate(email=email, first_name="P", last_name="Q"),
    )
    if role is None:
        return party
    held = db.query(Role).filter_by(tenant_id=tenant.id, slug=role).one_or_none()
    if held is None:
        held = Role(tenant_id=tenant.id, slug=role, name=role)
        db.add(held)
        db.flush()
    db.add(PartyRoleGrant(tenant_id=tenant.id, party_id=party.id, role_id=held.id))
    db.flush()
    return party


def test_the_accounts_right_changes_somebody_elses_sign_in_address(
    db: Session, tenant_row: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    stand_in(monkeypatch)
    admin = _person(db, tenant_row, "boss@example.com", "admin")
    member = _person(db, tenant_row, "member@example.com", "staff")

    updated = parties_service.update_person_party(
        db,
        member.id,
        PersonPartyUpdate(email="new@example.com"),
        actor_party_id=admin.id,
        own_code="123456",
    )

    assert updated.email == "new@example.com"


@pytest.mark.parametrize("asked_by", ["nobody", "without_the_right", "themselves"])
def test_a_sign_in_address_is_not_changed_otherwise(
    db: Session, tenant_row: Tenant, asked_by: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    stand_in(monkeypatch)  # the refusal is not the empty box's
    member = _person(db, tenant_row, "member@example.com", "admin")
    actor_id = {
        "nobody": None,
        "without_the_right": _person(db, tenant_row, "s@example.com", "staff").id,
        "themselves": member.id,
    }[asked_by]

    with pytest.raises(ConflictError):
        parties_service.update_person_party(
            db,
            member.id,
            PersonPartyUpdate(email="new@example.com"),
            actor_party_id=actor_id,
            own_code="123456",
        )
    assert member.email == "member@example.com"


# ── The own code, and what a moved address takes with it (D-789) ─────────────


def _asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The code is right only when it is 123456; what was tried is noted."""
    tried: list[str] = []

    def check(tenant_id: object, actor_id: object, code: str) -> None:
        tried.append(code)
        if code != "123456":
            raise ActionRefused("own_code_wrong")

    monkeypatch.setattr(own_code, "confirm_self", check)
    return tried


@pytest.mark.parametrize("code", ["", "000000"])
def test_without_the_right_code_nothing_is_changed(
    db: Session, tenant_row: Tenant, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    tried = _asked(monkeypatch)
    admin = _person(db, tenant_row, "boss@example.com", "admin")
    member = _person(db, tenant_row, "member@example.com", "staff")

    with pytest.raises(ConflictError):
        parties_service.update_person_party(
            db,
            member.id,
            PersonPartyUpdate(first_name="Other", email="new@example.com"),
            actor_party_id=admin.id,
            own_code=code,
        )

    assert tried == [code]
    assert member.email == "member@example.com"
    assert member.person_profile.first_name == "P"


def test_a_moved_address_is_told_recorded_and_ends_the_old_link(
    db: Session, tenant_row: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    _asked(monkeypatch)
    told: list[tuple[object, str]] = []
    monkeypatch.setattr(
        account_notices, "tell", lambda db, t, party, what: told.append((party, what))
    )
    admin = _person(db, tenant_row, "boss@example.com", "admin")
    member = _person(db, tenant_row, "member@example.com", "staff")
    link = one_time_links.issue(
        db,
        tenant_id=tenant_row.id,
        party_id=member.id,
        purpose=one_time_links.PASSWORD_RESET,
    )

    parties_service.update_person_party(
        db,
        member.id,
        PersonPartyUpdate(email="new@example.com"),
        actor_party_id=admin.id,
        own_code="123456",
    )

    assert told == [(member.id, "address")]
    assert one_time_links.redeem(db, tenant_id=tenant_row.id, token=link) is None
    written = db.query(AuditEvent).filter_by(
        action="access_admin.user.address_changed", entity_id=str(member.id)
    )
    assert written.count() == 1
    assert "example.com" not in str(written.one().details)


def test_a_contact_who_does_not_sign_in_asks_no_code(
    db: Session, tenant_row: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    tried = _asked(monkeypatch)
    contact = _person(db, tenant_row, "contact@example.com")

    parties_service.update_person_party(
        db, contact.id, PersonPartyUpdate(email="new@example.com")
    )

    assert tried == []
    assert contact.email == "new@example.com"


def test_a_company_that_signs_in_asks_the_code_too(
    db: Session, tenant_row: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    _asked(monkeypatch)
    admin = _person(db, tenant_row, "boss@example.com", "admin")
    company = parties_service.create_organization_party(
        db,
        tenant_row,
        OrganizationPartyCreate(legal_name="Acme", email="co@example.com"),
    )
    role = Role(tenant_id=tenant_row.id, slug="partner", name="Partner")
    db.add(role)
    db.flush()
    db.add(
        PartyRoleGrant(tenant_id=tenant_row.id, party_id=company.id, role_id=role.id)
    )
    db.flush()
    moved = OrganizationPartyUpdate(email="new-co@example.com")

    with pytest.raises(ConflictError):
        parties_service.update_organization_party(
            db, company.id, moved, actor_party_id=admin.id
        )
    assert company.email == "co@example.com"

    parties_service.update_organization_party(
        db, company.id, moved, actor_party_id=admin.id, own_code="123456"
    )
    assert company.email == "new-co@example.com"


def test_a_super_administrator_moves_an_address_with_a_code(
    db: Session, tenant_row: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    _asked(monkeypatch)
    boss = _person(db, tenant_row, "boss@example.com", SUPER_ROLE)
    member = _person(db, tenant_row, "member@example.com", "admin")
    moved = PersonPartyUpdate(email="new@example.com")

    with pytest.raises(ConflictError):
        parties_service.update_person_party(
            db, member.id, moved, actor_party_id=boss.id
        )
    parties_service.update_person_party(
        db, member.id, moved, actor_party_id=boss.id, own_code="123456"
    )

    assert member.email == "new@example.com"
