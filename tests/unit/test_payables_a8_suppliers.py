"""Supplier profiles (payables a8): service rules over in-memory SQLite.

The database-only rules (RLS, grants, CHECKs hit by direct SQL) are proved on
PostgreSQL in ``tests/test_payables_a8_postgres.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Party, PartyPerson, PartyType, Tenant
from dotmac_payables import models, service
from dotmac_payables.contracts import (
    Conflict,
    InvalidTransition,
    NotFound,
    SupplierKind,
    SupplierProfileInput,
)
from dotmac_payables.service import (
    create_supplier_profile,
    get_supplier_profile,
    list_supplier_profiles,
    read_supplier_tax_number,
    revise_supplier_profile,
    set_supplier_active,
    supplier_ref_for,
)
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

TENANT_A = uuid.uuid4()
TENANT_B = uuid.uuid4()
ORG_PARTY = uuid.uuid4()
PERSON_PARTY = uuid.uuid4()
THIRD_PARTY = uuid.uuid4()
OTHER_TENANT_PARTY = uuid.uuid4()
SCOPE = TenantScope(TENANT_A)

# Documentation-style values only.
TAX = "TIN-0000-1234"
CONTACT = "Pat Example"


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_payables": None}},
    )
    Tenant.__table__.create(engine)
    Party.__table__.create(engine)
    PartyPerson.__table__.create(engine)
    models.metadata_table("supplier_profiles").create(engine)
    with Session(engine) as session:
        session.add_all(
            [
                Tenant(id=TENANT_A, slug="alpha", name="Alpha"),
                Tenant(id=TENANT_B, slug="bravo", name="Bravo"),
            ]
        )
        session.flush()
        session.add_all(
            [
                Party(
                    id=ORG_PARTY,
                    tenant_id=TENANT_A,
                    party_type=PartyType.organization,
                    display_name="Example Fibre Ltd",
                ),
                Party(
                    id=PERSON_PARTY,
                    tenant_id=TENANT_A,
                    party_type=PartyType.person,
                    display_name="Sam Sole Trader",
                ),
                Party(
                    id=THIRD_PARTY,
                    tenant_id=TENANT_A,
                    party_type=PartyType.organization,
                    display_name="Third 100% Supplies",
                ),
                Party(
                    id=OTHER_TENANT_PARTY,
                    tenant_id=TENANT_B,
                    party_type=PartyType.organization,
                    display_name="Other Tenant Co",
                ),
            ]
        )
        session.flush()
        yield session
    engine.dispose()


def _input(**overrides: object) -> SupplierProfileInput:
    base = SupplierProfileInput(
        code="SUP-001",
        supplier_kind=SupplierKind.VENDOR,
        payment_terms_days=30,
        currency_code="NGN",
        tax_number=TAX,
        contact_name=CONTACT,
        billing_address="1 Example Road",
    )
    return replace(base, **overrides)  # type: ignore[arg-type]


def _create(db: Session, party: uuid.UUID = ORG_PARTY, **overrides: object):
    return create_supplier_profile(
        db, scope=SCOPE, party_id=party, profile=_input(**overrides)
    )


def _refused(exc: BaseException, *secrets: str) -> None:
    text = str(exc)
    for secret in secrets:
        assert secret not in text


# --- create ------------------------------------------------------------------


def test_create_reads_the_name_from_the_party_and_masks_the_tax_number(
    db: Session,
) -> None:
    record = _create(db)
    assert record.display_name == "Example Fibre Ltd"
    assert record.party_type == "organization"
    assert record.has_tax_number is True
    assert record.tax_number_suffix == TAX[-4:]
    assert TAX not in repr(record)
    assert CONTACT not in repr(record)
    row = db.get(models.SupplierProfile, record.id)
    assert TAX not in repr(row)
    assert supplier_ref_for(record.id) == str(record.id)


def test_a_person_party_is_accepted_for_a_sole_trader(db: Session) -> None:
    record = _create(db, PERSON_PARTY, code="SUP-P")
    assert record.party_type == "person"
    assert record.display_name == "Sam Sole Trader"


def test_a_short_tax_number_shows_nothing_but_its_presence(db: Session) -> None:
    record = _create(db, tax_number="1234567")  # 7 characters
    assert record.has_tax_number is True
    assert record.tax_number_suffix is None
    eight = _create(db, THIRD_PARTY, code="SUP-8", tax_number="12345678")
    assert eight.tax_number_suffix == "5678"


def test_no_tax_number_is_reported_as_absent(db: Session) -> None:
    record = _create(db, tax_number=None)
    assert (record.has_tax_number, record.tax_number_suffix) == (False, None)


def test_the_caller_may_supply_the_profile_id(db: Session) -> None:
    wanted = uuid.uuid4()
    record = create_supplier_profile(
        db, scope=SCOPE, party_id=ORG_PARTY, profile=_input(), profile_id=wanted
    )
    assert record.id == wanted


def test_create_never_creates_a_party(db: Session) -> None:
    before = db.scalar(select(func.count()).select_from(Party))
    with pytest.raises(NotFound):
        create_supplier_profile(
            db, scope=SCOPE, party_id=uuid.uuid4(), profile=_input()
        )
    assert db.scalar(select(func.count()).select_from(Party)) == before


def test_a_party_of_another_tenant_is_refused(db: Session) -> None:
    with pytest.raises(NotFound):
        create_supplier_profile(
            db, scope=SCOPE, party_id=OTHER_TENANT_PARTY, profile=_input()
        )


def test_duplicate_code_and_second_profile_for_a_party_are_refused(
    db: Session,
) -> None:
    _create(db)
    with pytest.raises(Conflict) as code_taken:
        _create(db, THIRD_PARTY)  # same code, other party
    assert code_taken.value.code == "supplier_code_taken"
    _refused(code_taken.value, TAX, CONTACT)
    with pytest.raises(Conflict) as party_taken:
        _create(db, ORG_PARTY, code="SUP-OTHER")
    assert party_taken.value.code == "supplier_party_taken"
    _refused(party_taken.value, TAX, CONTACT)


def test_two_suppliers_may_share_a_tax_number(db: Session) -> None:
    _create(db)
    _create(db, THIRD_PARTY, code="SUP-002")  # same TAX
    page = list_supplier_profiles(db, scope=SCOPE)
    assert page.total == 2


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"supplier_kind": "reseller"}, "supplier_kind"),
        ({"payment_terms_days": -1}, "supplier_terms"),
        ({"payment_terms_days": True}, "supplier_terms"),
        ({"currency_code": "n g"}, "supplier_currency"),
        ({"currency_code": "NG"}, "supplier_currency"),
        ({"currency_code": "N1N"}, "supplier_currency"),
        ({"code": "   "}, "supplier_code"),
        ({"code": "X" * 41}, "supplier_text_too_long"),
        ({"tax_number": "9" * 51}, "supplier_text_too_long"),
        (
            {"supplier_kind": SupplierKind.RELATED_PARTY, "is_related_party": False},
            "supplier_related_flag_missing",
        ),
        (
            {"related_party_relationship": "director's company"},
            "supplier_related_text_without_flag",
        ),
        (
            {"withholding_applicable": True, "withholding_tax_code_ref": None},
            "supplier_withholding_code_missing",
        ),
    ],
)
def test_bad_profiles_are_refused_without_echoing_values(
    db: Session, overrides: dict[str, object], code: str
) -> None:
    with pytest.raises(InvalidTransition) as raised:
        _create(db, **overrides)
    assert raised.value.code == code
    _refused(raised.value, TAX, CONTACT)


def test_a_clean_related_party_and_a_withholding_profile_are_accepted(
    db: Session,
) -> None:
    record = _create(
        db,
        supplier_kind="related_party",
        is_related_party=True,
        related_party_relationship="subsidiary",
        withholding_applicable=True,
        withholding_tax_code_ref="tax:wht-5",
        code="  SUP-R  ",
        currency_code=" ngn ",
    )
    assert record.code == "SUP-R"
    assert record.currency_code == "NGN"
    assert record.related_party_relationship == "subsidiary"


# --- reads -------------------------------------------------------------------


def test_get_by_id_or_code_and_tenant_isolation(db: Session) -> None:
    record = _create(db)
    assert get_supplier_profile(db, scope=SCOPE, profile_id=record.id).code == "SUP-001"
    got = get_supplier_profile(db, scope=SCOPE, code=" SUP-001 ")
    assert got.contact_name == CONTACT
    assert got.billing_address == "1 Example Road"
    assert TAX not in repr(got)
    with pytest.raises(NotFound):
        get_supplier_profile(db, scope=TenantScope(TENANT_B), profile_id=record.id)
    with pytest.raises(InvalidTransition):
        get_supplier_profile(db, scope=SCOPE)
    with pytest.raises(InvalidTransition):
        get_supplier_profile(db, scope=SCOPE, profile_id=record.id, code="SUP-001")


def test_lists_leave_out_personal_fields_and_mask_the_tax_number(db: Session) -> None:
    _create(db)
    page = list_supplier_profiles(db, scope=SCOPE)
    item = page.items[0]
    for left_out in (
        "contact_name",
        "billing_address",
        "remittance_address",
        "registration_number",
        "tax_number",
    ):
        assert not hasattr(item, left_out)
    assert item.tax_number_suffix == TAX[-4:]
    assert item.display_name == "Example Fibre Ltd"
    assert TAX not in repr(page)
    assert CONTACT not in repr(page)


def test_search_covers_code_and_party_name_but_never_the_tax_number(
    db: Session,
) -> None:
    _create(db)
    _create(db, PERSON_PARTY, code="ABC-7", tax_number="TIN-7777-0001")
    by_name = list_supplier_profiles(db, scope=SCOPE, search="fibre")
    assert [i.code for i in by_name.items] == ["SUP-001"]
    by_code = list_supplier_profiles(db, scope=SCOPE, search="abc")
    assert [i.code for i in by_code.items] == ["ABC-7"]
    for guess in (TAX, "TIN-7777-0001", "7777", TAX[-4:]):
        assert list_supplier_profiles(db, scope=SCOPE, search=guess).items == ()


def test_search_wildcards_are_literal(db: Session) -> None:
    _create(db)
    _create(db, THIRD_PARTY, code="SUP-002", tax_number=None)
    # A bare % matches only the one name holding a literal percent sign; an
    # unescaped wildcard would match both rows.
    assert list_supplier_profiles(db, scope=SCOPE, search="%").total == 1
    assert list_supplier_profiles(db, scope=SCOPE, search="_").total == 0
    assert list_supplier_profiles(db, scope=SCOPE, search="100%").total == 1


def test_active_filter_paging_and_tenant_isolation(db: Session) -> None:
    first = _create(db)
    _create(db, THIRD_PARTY, code="SUP-002", tax_number=None)
    set_supplier_active(db, scope=SCOPE, profile_id=first.id, active=False)
    assert list_supplier_profiles(db, scope=SCOPE, is_active=True).total == 1
    assert list_supplier_profiles(db, scope=SCOPE, is_active=False).total == 1
    page = list_supplier_profiles(db, scope=SCOPE, limit=1, offset=1)
    assert (page.total, len(page.items), page.items[0].code) == (2, 1, "SUP-002")
    assert list_supplier_profiles(db, scope=TenantScope(TENANT_B)).total == 0
    for bad in ({"limit": 0}, {"limit": 201}, {"offset": -1}):
        with pytest.raises(InvalidTransition):
            list_supplier_profiles(db, scope=SCOPE, **bad)


def test_the_full_tax_number_has_one_reader(db: Session) -> None:
    record = _create(db)
    assert read_supplier_tax_number(db, scope=SCOPE, profile_id=record.id) == TAX
    with pytest.raises(NotFound):
        read_supplier_tax_number(db, scope=TenantScope(TENANT_B), profile_id=record.id)


# --- revise and activate -------------------------------------------------------


def test_revise_returns_field_names_never_values(db: Session) -> None:
    record = _create(db)
    change = revise_supplier_profile(
        db,
        scope=SCOPE,
        profile_id=record.id,
        profile=_input(
            payment_terms_days=45,
            tax_number="TIN-9999-8888",
            withholding_applicable=True,
            withholding_tax_code_ref="tax:wht-5",
        ),
    )
    assert change.changed_fields == (
        "tax_number",
        "payment_terms_days",
        "withholding_applicable",
        "withholding_tax_code_ref",
    )
    assert "TIN-9999-8888" not in repr(change)
    assert read_supplier_tax_number(db, scope=SCOPE, profile_id=record.id) == (
        "TIN-9999-8888"
    )
    again = revise_supplier_profile(
        db,
        scope=SCOPE,
        profile_id=record.id,
        profile=_input(
            payment_terms_days=45,
            tax_number="TIN-9999-8888",
            withholding_applicable=True,
            withholding_tax_code_ref="tax:wht-5",
        ),
    )
    assert again.changed_fields == ()


def test_revise_replaces_every_editable_field(db: Session) -> None:
    record = _create(db, contact_name=CONTACT)
    revise_supplier_profile(
        db,
        scope=SCOPE,
        profile_id=record.id,
        profile=_input(contact_name=None, billing_address=None),
    )
    got = get_supplier_profile(db, scope=SCOPE, profile_id=record.id)
    assert got.contact_name is None
    assert got.billing_address is None


def test_revise_keeps_the_party_and_refuses_a_taken_code(db: Session) -> None:
    first = _create(db)
    _create(db, THIRD_PARTY, code="SUP-002")
    with pytest.raises(Conflict) as taken:
        revise_supplier_profile(
            db, scope=SCOPE, profile_id=first.id, profile=_input(code="SUP-002")
        )
    assert taken.value.code == "supplier_code_taken"
    _refused(taken.value, TAX, CONTACT)
    assert get_supplier_profile(db, scope=SCOPE, profile_id=first.id).party_id == (
        ORG_PARTY
    )


def test_revise_refuses_withholding_without_a_code_and_other_tenants(
    db: Session,
) -> None:
    record = _create(db)
    with pytest.raises(InvalidTransition):
        revise_supplier_profile(
            db,
            scope=SCOPE,
            profile_id=record.id,
            profile=_input(withholding_applicable=True),
        )
    with pytest.raises(NotFound):
        revise_supplier_profile(
            db, scope=TenantScope(TENANT_B), profile_id=record.id, profile=_input()
        )


def test_revise_locks_and_refreshes_the_row() -> None:
    source = service.revise_supplier_profile.__globals__["_profile_row"]
    import inspect

    assert "with_for_update" in inspect.getsource(source)
    assert "populate_existing" in inspect.getsource(source)
    revise = inspect.getsource(service.revise_supplier_profile)
    assert "lock=True" in revise
    assert "lock=True" in inspect.getsource(service.set_supplier_active)


def test_set_active_reports_only_a_real_change(db: Session) -> None:
    record = _create(db)
    assert (
        set_supplier_active(
            db, scope=SCOPE, profile_id=record.id, active=True
        ).changed_fields
        == ()
    )
    assert set_supplier_active(
        db, scope=SCOPE, profile_id=record.id, active=False
    ).changed_fields == ("is_active",)
    assert (
        get_supplier_profile(db, scope=SCOPE, profile_id=record.id).is_active is False
    )
    with pytest.raises(InvalidTransition):
        set_supplier_active(db, scope=SCOPE, profile_id=record.id, active="no")  # type: ignore[arg-type]


# --- database errors never reach the caller raw -----------------------------------


class _FakeOrig(Exception):
    def __init__(self, constraint: str, detail: str) -> None:
        super().__init__(detail)
        self.diag = SimpleNamespace(constraint_name=constraint)


@pytest.mark.parametrize(
    ("constraint", "exception", "code"),
    [
        ("uq_supplier_profiles_tenant_code", Conflict, "supplier_code_taken"),
        ("uq_supplier_profiles_tenant_party", Conflict, "supplier_party_taken"),
        ("fk_supplier_profiles_tenant_party", Conflict, "supplier_party_missing"),
        ("ck_supplier_profiles_kind", InvalidTransition, "supplier_rule_refused"),
        ("something_else", Conflict, "supplier_refused"),
    ],
)
def test_integrity_errors_become_module_refusals_with_no_cause(
    db: Session, constraint: str, exception: type[Exception], code: str
) -> None:
    secret = f"Key (tax_number)=({TAX}) contact {CONTACT}"

    def boom() -> None:
        raise IntegrityError("INSERT", {}, _FakeOrig(constraint, secret))

    with pytest.raises(exception) as raised:
        service._write_profile(db, boom)
    assert raised.value.code == code
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__ is True
    _refused(raised.value, TAX, CONTACT, "Key (")


# --- review fixes (R1 to R4, M2) ---------------------------------------------------


def _statements(db: Session):
    from sqlalchemy import event

    seen: list[str] = []
    engine = db.get_bind()

    def capture(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    return engine, capture, seen


def test_create_and_get_read_only_the_party_columns_the_requirement_proves(
    db: Session,
) -> None:
    from sqlalchemy import event

    engine, capture, seen = _statements(db)
    try:
        record = _create(db)
        get_supplier_profile(db, scope=SCOPE, profile_id=record.id)
        list_supplier_profiles(db, scope=SCOPE)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    party_selects = [s for s in seen if "FROM parties" in s or "JOIN parties" in s]
    assert party_selects
    for statement in party_selects:
        assert "parties.email" not in statement
        assert "parties.custom_fields" not in statement
        assert "parties.is_active" not in statement


def test_revising_without_a_tax_number_keeps_the_stored_one(db: Session) -> None:
    record = _create(db)
    change = revise_supplier_profile(
        db,
        scope=SCOPE,
        profile_id=record.id,
        profile=_input(tax_number=None, payment_terms_days=60),
    )
    assert change.changed_fields == ("payment_terms_days",)
    assert read_supplier_tax_number(db, scope=SCOPE, profile_id=record.id) == TAX


def test_clearing_the_tax_number_needs_the_explicit_flag(db: Session) -> None:
    record = _create(db)
    change = revise_supplier_profile(
        db,
        scope=SCOPE,
        profile_id=record.id,
        profile=_input(tax_number=None),
        clear_tax_number=True,
    )
    assert change.changed_fields == ("tax_number",)
    assert read_supplier_tax_number(db, scope=SCOPE, profile_id=record.id) is None
    assert (
        get_supplier_profile(db, scope=SCOPE, profile_id=record.id).has_tax_number
        is False
    )


def test_replacing_the_tax_number_works_and_naming_both_is_refused(
    db: Session,
) -> None:
    record = _create(db)
    revise_supplier_profile(
        db,
        scope=SCOPE,
        profile_id=record.id,
        profile=_input(tax_number="TIN-5555-6666"),
    )
    assert (
        read_supplier_tax_number(db, scope=SCOPE, profile_id=record.id)
        == "TIN-5555-6666"
    )
    with pytest.raises(InvalidTransition) as both:
        revise_supplier_profile(
            db,
            scope=SCOPE,
            profile_id=record.id,
            profile=_input(tax_number="TIN-7777-8888"),
            clear_tax_number=True,
        )
    assert both.value.code == "supplier_tax_number_conflict"
    _refused(both.value, "TIN-7777-8888")
    assert (
        read_supplier_tax_number(db, scope=SCOPE, profile_id=record.id)
        == "TIN-5555-6666"
    )


@pytest.mark.parametrize("padding", ["\t", "\u00a0", "\n", "\u3000", "\u2003"])
def test_codes_are_stripped_of_every_end_character_python_strips(
    db: Session, padding: str
) -> None:
    record = _create(db, code=f"{padding}SUP-9{padding}")
    assert record.code == "SUP-9"
    with pytest.raises(InvalidTransition):
        _create(db, THIRD_PARTY, code=padding)  # only padding: empty


def test_text_with_a_nul_is_refused_without_echoing_it(db: Session) -> None:
    for field in ("contact_name", "billing_address", "tax_number", "code"):
        with pytest.raises(InvalidTransition) as raised:
            _create(db, **{field: f"{TAX}\x00x"})
        assert raised.value.code == "supplier_text_invalid"
        _refused(raised.value, TAX, CONTACT)


def test_other_database_errors_have_their_parameters_hidden(db: Session) -> None:
    from sqlalchemy.exc import OperationalError

    secret = {"tax_number": TAX, "contact_name": CONTACT}

    def boom() -> None:
        raise OperationalError(
            "INSERT INTO supplier_profiles ...", secret, Exception("lock timeout")
        )

    with pytest.raises(OperationalError) as raised:
        service._write_profile(db, boom)
    assert TAX not in str(raised.value)
    assert CONTACT not in str(raised.value)
    # Prove the assertion can fail: an unhidden error does carry the parameters.
    plain = OperationalError(
        "INSERT INTO supplier_profiles ...", secret, Exception("x")
    )
    assert TAX in str(plain)


def test_the_relationship_and_registration_number_stay_out_of_repr(
    db: Session,
) -> None:
    record = _create(
        db,
        supplier_kind="related_party",
        is_related_party=True,
        related_party_relationship="brother of the director",
        registration_number="RC-123456",
    )
    given = _input(
        is_related_party=True,
        related_party_relationship="brother of the director",
        registration_number="RC-123456",
    )
    for shown in (repr(record), repr(given)):
        assert "brother" not in shown
        assert "RC-123456" not in shown
