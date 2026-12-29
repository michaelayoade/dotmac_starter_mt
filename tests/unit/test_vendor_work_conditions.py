"""The conditions under which outsiders were let into vendor work: one test each,
failing when its condition is broken. Written, not run."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import Enum
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.doctype import NamedBy, kind_named
from dotmac_kernel.web_surfaces import INSTALLER
from dotmac_payables import records as payables
from dotmac_procurement import commitments, vendor_work
from dotmac_procurement.contracts import (
    STAFF_SOURCE,
    BidStatus,
    ContractError,
    SourcingStatus,
)
from dotmac_procurement.manifest import module
from dotmac_procurement.models import (
    BidSubmission,
    SourcingEvent,
    SourcingInvitation,
    VendorPerson,
)
from dotmac_procurement.sections import request_barred, unsealed
from dotmac_procurement.vendor_people import OWN_VENDOR, own_vendor, vendors_of
from sqlalchemy import Table, create_engine, insert, select, update
from sqlalchemy.orm import Session

TENANT = uuid4()
NOW = datetime.now(UTC)

#: Every record a person outside sees.
OUTSIDE = (
    "quote_request",
    "quote_request_line",
    "quote_invitation",
    "vendor_quote",
    "vendor_quote_line",
    "purchase_order",
    "purchase_order_line",
    "goods_receipt",
    "goods_receipt_line",
    "supplier_bill",
)


@pytest.fixture
def db() -> Any:
    engine = create_engine(
        "sqlite://",
        execution_options={"schema_translate_map": {"mod_procurement": None}},
    )
    for model in (VendorPerson, SourcingEvent, BidSubmission, SourcingInvitation):
        model.__table__.create(engine, checkfirst=True)
    with Session(engine) as session:
        session.connection().exec_driver_sql("PRAGMA ignore_check_constraints=1")
        yield session


def _row(table: Table, **said: Any) -> dict[str, Any]:
    """A row with something in every column the table requires."""
    out = dict(said)
    for column in table.columns:
        if column.name in out or column.nullable:
            continue
        if column.default is not None or column.server_default is not None:
            continue
        kind = column.type.python_type
        if issubclass(kind, Enum):
            out[column.name] = next(iter(kind))
        elif kind is datetime:
            out[column.name] = NOW
        elif kind is str:
            out[column.name] = "x"
        elif kind in (int, Decimal, bool):
            out[column.name] = kind(0)
        else:
            out[column.name] = uuid4() if kind.__name__ == "UUID" else NOW.date()
    return out


def _member(db: Session, person: Any, vendor: Any) -> None:
    db.execute(
        insert(VendorPerson).values(
            _row(
                VendorPerson.__table__,
                id=uuid4(),
                tenant_id=TENANT,
                person_id=person,
                supplier_id=vendor,
                status="active",
            )
        )
    )


def _word(code: str) -> NamedBy | None:
    found = kind_named(code)
    assert found is not None
    shown = next(s for s in found[0].shown if s.audience == INSTALLER)
    return shown.through


def test_a_membership_is_nobodys_to_give_and_ending_it_works_at_once(db) -> None:
    right = next(
        p for p in module.permissions if p.code == "procurement.vendor_person.change"
    )
    assert tuple(right.default_roles) == (right.code,) and right.sensitive
    person, vendor = uuid4(), uuid4()
    _member(db, person, vendor)
    assert db.scalars(vendors_of(person)).all() == [vendor]
    db.execute(update(VendorPerson).values(status="ended"))
    assert db.scalars(vendors_of(person)).all() == []


def test_b_after_closing_by_the_servers_clock_no_quote_changes() -> None:
    request = SimpleNamespace(
        status=SourcingStatus.PUBLISHED,
        opens_at=NOW - timedelta(days=2),
        closes_at=NOW - timedelta(seconds=1),
    )
    with pytest.raises(ContractError):
        vendor_work._takes_quotes(request)  # type: ignore[arg-type]


def test_c_while_quotes_are_closed_staff_see_none_of_a_vendors(db) -> None:
    event = uuid4()
    db.execute(
        insert(SourcingEvent).values(
            _row(
                SourcingEvent.__table__,
                id=event,
                tenant_id=TENANT,
                status=SourcingStatus.PUBLISHED,
                amounts_sealed=True,
            )
        )
    )
    me, other = uuid4(), uuid4()
    quotes = {
        "sent": (BidStatus.SUBMITTED, "procurement.vendor", None),
        "typing": (BidStatus.DRAFT, "procurement.vendor", None),
        "mine": (BidStatus.DRAFT, STAFF_SOURCE, me),
        "theirs": (BidStatus.DRAFT, STAFF_SOURCE, other),
    }
    for name, (status, source, typed_by) in quotes.items():
        db.execute(
            insert(BidSubmission).values(
                _row(
                    BidSubmission.__table__,
                    id=uuid4(),
                    tenant_id=TENANT,
                    event_id=event,
                    status=status,
                    source_owner=source,
                    typed_by=typed_by,
                    source_event_id=name,
                    response_number=name,
                    supplier_ref=name,
                )
            )
        )
    viewer = SimpleNamespace(person_id=me)
    seen = select(BidSubmission.response_number).where(unsealed(viewer))  # type: ignore[arg-type]
    assert db.scalars(seen).all() == ["mine"]


def test_d_a_vendors_person_cannot_approve_that_vendors_order(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    person, vendor = uuid4(), uuid4()
    _member(db, person, vendor)
    assert own_vendor(db, TENANT, person, vendor) == OWN_VENDOR
    monkeypatch.setattr(commitments, "object_session", lambda row: db)
    order = SimpleNamespace(
        tenant_id=TENANT, supplier_party_id=vendor, approved_at=None
    )
    with pytest.raises(ContractError, match="belong to this vendor"):
        commitments._approve_order(
            SimpleNamespace(actor_id=str(person)),  # type: ignore[arg-type]
            order,
            SimpleNamespace(),  # type: ignore[arg-type]
            NOW,
        )
    assert order.approved_at is None


def test_d_whoever_has_a_stake_in_a_request_sees_nothing_of_it(db) -> None:
    person, vendor, event = uuid4(), uuid4(), uuid4()
    db.execute(
        insert(SourcingEvent).values(
            _row(
                SourcingEvent.__table__,
                id=event,
                tenant_id=TENANT,
                status=SourcingStatus.PUBLISHED,
                opens_at=NOW,
            )
        )
    )
    db.execute(
        insert(SourcingInvitation).values(
            _row(
                SourcingInvitation.__table__,
                id=uuid4(),
                tenant_id=TENANT,
                event_id=event,
                supplier_party_id=vendor,
            )
        )
    )
    viewer: Any = SimpleNamespace(person_id=person)
    seen = select(SourcingEvent.id).where(request_barred(viewer))
    assert db.scalars(seen).all() == [event]
    _member(db, person, vendor)
    assert db.scalars(seen).all() == []
    # ending the membership after the request went out changes nothing
    db.execute(
        update(VendorPerson).values(status="ended", ended_at=NOW + timedelta(hours=1))
    )
    assert db.scalars(seen).all() == []


def test_e_no_road_of_the_portal_reaches_a_bank_account() -> None:
    assert payables.SupplierBankAccount.__kind__.shown == ()
    for code in OUTSIDE:
        found = kind_named(code)
        assert found is not None
        for said in found[0].shown:
            assert not [name for name in said.fields if "bank" in name]
            assert not said.secrets


def test_f_every_outside_record_is_reached_through_own_rows_only() -> None:
    """A record that isn't theirs is then not found, as one that doesn't exist;
    an account column or a kind open to all would answer differently."""
    for code in OUTSIDE:
        found = kind_named(code)
        assert found is not None
        kind = found[0]
        said = next(s for s in kind.shown if s.audience == INSTALLER)
        assert not said.account
        word = said.through
        if word is None:
            assert kind.parent in said.fields
            continue
        while word.held_by is not None:
            word = word.held_by
        assert word.of == "procurement.vendor_person" and word.signed_in
        assert dict(word.while_)["status"] == ("active",)


def test_a_round_set_aside_does_not_say_whose_choice_stands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []
    monkeypatch.setattr(vendor_work, "_went_out", lambda *_: None)
    monkeypatch.setattr(vendor_work, "own_vendor", lambda *_: None)
    db = SimpleNamespace(scalar=lambda query: asked.append(str(query)))
    ctx = SimpleNamespace(db=db, tenant_id=uuid4(), actor_id=uuid4())

    vendor_work._own_choice(ctx, uuid4())

    assert "set_aside_at IS NULL" in asked[0]
