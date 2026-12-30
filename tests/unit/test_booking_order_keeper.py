"""Without accounting, what is to be booked is kept, once per document."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from dotmac_kernel import booking
from dotmac_kernel.booking import (
    Entry,
    LedgerRefusal,
    Line,
    OrderKeeper,
    ended_before_sent,
    kept_not_sent,
    mark_sent,
)
from dotmac_kernel.models import Base, BookingOrder, BookingOrderSent, Tenant
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session


def test_one_order_per_document_and_a_reversal_ends_it() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(
        engine,
        tables=[
            Tenant.__table__,
            BookingOrder.__table__,
            BookingOrderSent.__table__,
        ],
    )
    with Session(engine) as db:
        tenant = Tenant(slug="a", name="A")
        db.add(tenant)
        db.flush()
        keeper = OrderKeeper()
        about = {
            "tenant_id": tenant.id,
            "owner": "banking",
            "kind": "bank_transfer",
            "document_id": uuid.uuid4(),
        }
        debit, credit = uuid.uuid4(), uuid.uuid4()

        def entry(amount: str) -> Entry:
            lines = (
                Line(debit, debit=Decimal(amount)),
                Line(credit, credit=Decimal(amount)),
            )
            return Entry(date(2026, 8, 19), "NGN", lines)

        assert keeper.book(db, **about, entry=entry("10"), actor_id="u") is None
        assert keeper.book(db, **about, entry=entry("10.00"), actor_id="u") is None
        with pytest.raises(LedgerRefusal, match="other content"):
            keeper.book(db, **about, entry=entry("11"), actor_id="u")
        (order,) = kept_not_sent(db, tenant.id)
        mark_sent(db, tenant.id, [order])
        assert kept_not_sent(db, tenant.id) == []
        keeper.reverse(db, **about, day=date(2026, 8, 20), reason="x", actor_id="u")
        (row,) = db.scalars(select(BookingOrder))
        assert row.ended_on == date(2026, 8, 20)
        assert keeper.booked(db, **about) is None
        (taken_back,) = kept_not_sent(db, tenant.id)
        assert taken_back.part == "end"
        # sent in a total: its taking back goes there too
        assert not taken_back.here
        # R1: had these books booked it, its taking back would go to them
        db.add(
            BookingOrderSent(
                tenant_id=tenant.id,
                owner="banking",
                order_id=taken_back.order_id,
                part="here",
            )
        )
        db.flush()
        (stays,) = kept_not_sent(db, tenant.id)
        assert stays.here


def test_d503_what_the_books_booked_and_is_taken_back_while_away_is_kept() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(
        engine,
        tables=[
            Tenant.__table__,
            BookingOrder.__table__,
            BookingOrderSent.__table__,
        ],
    )
    with Session(engine) as db:
        tenant = Tenant(slug="a", name="A")
        db.add(tenant)
        db.flush()
        keeper = OrderKeeper()
        document_id = uuid.uuid4()
        about = {
            "tenant_id": tenant.id,
            "owner": "payroll",
            "kind": "run",
            "document_id": document_id,
        }
        back = {"day": date(2026, 8, 20), "reason": "x", "actor_id": "u"}

        # never booked by anybody: nothing to keep
        keeper.reverse(db, **about, **back)
        assert kept_not_sent(db, tenant.id) == []

        db.add(
            BookingOrderSent(
                tenant_id=tenant.id,
                owner="payroll",
                order_id=document_id,
                part="here",
            )
        )
        db.flush()
        keeper.reverse(db, **about, **back)
        keeper.reverse(db, **about, **back)

        (order,) = kept_not_sent(db, tenant.id)
        assert (order.part, order.document_id) == ("end", document_id)
        assert order.ended_on == date(2026, 8, 20)
        assert order.here
        assert order.entry["lines"] == []


def test_d2505_what_was_taken_back_before_it_was_sent_is_said_apart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # only the keeper's own table is here
    monkeypatch.setattr(booking, "_OWN_LISTS", {})
    monkeypatch.setattr(booking, "_OWN_ENDED", {})
    engine = create_engine("sqlite://")
    Base.metadata.create_all(
        engine,
        tables=[
            Tenant.__table__,
            BookingOrder.__table__,
            BookingOrderSent.__table__,
        ],
    )
    with Session(engine) as db:
        tenant = Tenant(slug="a", name="A")
        other = Tenant(slug="b", name="B")
        db.add_all([tenant, other])
        db.flush()
        keeper = OrderKeeper()
        lines = (
            Line(uuid.uuid4(), debit=Decimal(10)),
            Line(uuid.uuid4(), credit=Decimal(10)),
        )
        entry = Entry(date(2026, 1, 10), "NGN", lines)

        def about(tenant_id: uuid.UUID) -> dict[str, object]:
            return {
                "tenant_id": tenant_id,
                "owner": "expenses",
                "kind": "payment",
                "document_id": uuid.uuid4(),
            }

        back = {"day": date(2026, 1, 12), "reason": "x", "actor_id": "u"}
        gone, stays, sent, others = (
            about(tenant.id),
            about(tenant.id),
            about(tenant.id),
            about(other.id),
        )
        for one in (gone, stays, sent, others):
            keeper.book(db, **one, entry=entry, actor_id="u")
        mark_sent(
            db,
            tenant.id,
            [
                order
                for order in kept_not_sent(db, tenant.id)
                if order.document_id == sent["document_id"]
            ],
        )
        for one in (gone, sent, others):
            keeper.reverse(db, **one, **back)

        # a total to others hears of neither half of what it never had
        waiting = {(o.document_id, o.part) for o in kept_not_sent(db, tenant.id)}
        assert waiting == {
            (stays["document_id"], "book"),
            (sent["document_id"], "end"),
        }
        (order,) = ended_before_sent(db, tenant.id)
        assert order.document_id == gone["document_id"]
        assert (order.part, order.ended_on) == ("book", date(2026, 1, 12))
        assert order.entry["day"] == "2026-01-10"
        assert order.entered_at is not None
        assert order.ended_at is not None

        # both halves booked: it is on no list any more
        mark_sent(db, tenant.id, [order, replace(order, part="end")])
        assert ended_before_sent(db, tenant.id) == []
        assert gone["document_id"] not in {
            o.document_id for o in kept_not_sent(db, tenant.id)
        }
