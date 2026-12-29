"""Contacts, their marks, and addresses. Written with the code; not yet run."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from dotmac_customers import addresses, contacts, models, points
from dotmac_customers.contracts import Conflict
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Tenant
from dotmac_kernel.places import Level, Place
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT, ACTOR = uuid.uuid4(), uuid.uuid4()
SCOPE = TenantScope(TENANT)


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    offered = {
        points.MARKS_POINT: {
            "tickets_visits": points.TICKETS_VISITS,
            "bills": points.MarkKind("bills", "Bills and payments", staff_only=True),
        },
        points.ADDRESS_USES_POINT: {"post": points.POST},
        points.ADDRESS_CONDITIONS_POINT: {},
    }
    monkeypatch.setattr(points, "by_code", lambda point: offered.get(point, {}))
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_customers": None}},
    )
    for table in (Tenant.__table__, AuditEvent.__table__, Place.__table__):
        table.create(engine)
    for name in models.TENANT_TABLES:
        models.metadata_table(name).create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="alpha", name="Alpha"))
        session.flush()
        yield session
    engine.dispose()


def _account(db: Session) -> uuid.UUID:
    row = models.CustomerAccount(
        tenant_id=TENANT, account_number="A-1", display_name="Made Up"
    )
    db.add(row)
    db.flush()
    return row.id


def _contact(db: Session, account_id: uuid.UUID) -> models.CustomerContact:
    row = models.CustomerContact(
        tenant_id=TENANT, account_id=account_id, party_id=uuid.uuid4()
    )
    db.add(row)
    db.flush()
    return row


def _area(db: Session, level: Level) -> uuid.UUID:
    row = Place(tenant_id=TENANT, name=level.value, level=level, active=True)
    db.add(row)
    db.flush()
    return row.id


def test_a_mark_counts_only_for_its_own_kind(db: Session) -> None:
    account = _account(db)
    contact = _contact(db, account)
    contacts.set_mark(
        db, scope=SCOPE, actor=ACTOR, contact_id=contact.id, mark="bills", on=True
    )
    held = contacts.marked(db, scope=SCOPE, account_id=account)
    assert [c.contact_id for c in held["bills"]] == [contact.id]
    assert held["tickets_visits"] == ()


def test_a_customer_never_sets_a_staff_mark(db: Session) -> None:
    contact = _contact(db, _account(db))
    with pytest.raises(Conflict):
        contacts.set_mark(
            db,
            scope=SCOPE,
            actor=ACTOR,
            contact_id=contact.id,
            mark="bills",
            on=True,
            by_customer=True,
        )


def test_a_changed_phone_stops_marks_and_may_act(db: Session) -> None:
    account = _account(db)
    contact = _contact(db, account)
    contacts.change_contact(
        db, scope=SCOPE, actor=ACTOR, contact_id=contact.id, values={"may_act": True}
    )
    contacts.set_mark(
        db, scope=SCOPE, actor=ACTOR, contact_id=contact.id, mark="bills", on=True
    )
    contacts.stop_for_party(db, TENANT, contact.party_id)
    db.refresh(contact)
    assert contact.may_act is False
    assert contacts.marked(db, scope=SCOPE, account_id=account)["bills"] == ()


def test_an_ended_contact_gets_nothing(db: Session) -> None:
    account = _account(db)
    contact = _contact(db, account)
    contacts.set_active(
        db, scope=SCOPE, actor=ACTOR, contact_id=contact.id, active=False
    )
    with pytest.raises(Conflict):
        contacts.set_mark(
            db, scope=SCOPE, actor=ACTOR, contact_id=contact.id, mark="bills", on=True
        )
    with pytest.raises(Conflict):
        contacts.change_contact(
            db,
            scope=SCOPE,
            actor=ACTOR,
            contact_id=contact.id,
            values={"may_act": True},
        )


def test_an_address_needs_a_local_government_and_has_one_main(db: Session) -> None:
    account = _account(db)
    values = addresses.AddressValues(area_id=_area(db, Level.STATE), street="One")
    with pytest.raises(Conflict):
        addresses.add_address(
            db,
            scope=SCOPE,
            actor=ACTOR,
            account_id=account,
            use_code="post",
            values=values,
        )
    area = _area(db, Level.LOCAL_GOVERNMENT)
    first, second = (
        addresses.add_address(
            db,
            scope=SCOPE,
            actor=ACTOR,
            account_id=account,
            use_code="post",
            values=addresses.AddressValues(area_id=area, street=street),
        )
        for street in ("One", "Two")
    )
    assert (first.main, second.main) == (True, False)
    addresses.make_main(db, scope=SCOPE, actor=ACTOR, address_id=second.id)
    db.refresh(first)
    assert (first.main, second.main) == (False, True)
    addresses.set_in_use(
        db, scope=SCOPE, actor=ACTOR, address_id=second.id, in_use=False
    )
    assert (second.in_use, second.main) == (False, False)
