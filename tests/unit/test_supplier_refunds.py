"""Money a supplier pays back. The database's own guards are proven on
Postgres with the trial upgrade."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import match, refunds
from dotmac_payables.contracts import InvalidAmount, InvalidTransition
from dotmac_payables.models import CreditNote
from dotmac_payables.records import advance_left

DAY = date(2026, 12, 27)
NOW = datetime(2026, 12, 27, 9, tzinfo=UTC)
SUPPLIER = uuid.uuid4()


@pytest.fixture
def _no_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(refunds, "object_session", lambda row: None)
    monkeypatch.setattr(refunds, "company_day", lambda db, tenant, at: at.date())


class _Locked:
    tenant_id = uuid.uuid4()

    def __init__(self, **rows: object) -> None:
        self.rows = rows

    def one(self, model: type) -> object:
        return self.rows.get("note" if model is CreditNote else "advance")


def _refund(amount: str, *, of: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        supplier=SUPPLIER,
        credit=uuid.uuid4() if of == "credit" else None,
        advance=uuid.uuid4() if of == "advance" else None,
        refunded=Decimal(amount),
        refunded_on=DAY,
        currency_code="NGN",
    )


def _note(unused: str) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        status="APPROVED",
        supplier_ref=str(SUPPLIER),
        currency_code="NGN",
        credit_date=DAY,
        available_amount=Decimal(unused),
    )


def test_a_refund_of_a_credit_lowers_what_is_unused_and_says_it_is_owed() -> None:
    note = _note("100")

    (event,) = refunds.take(_Locked(note=note), _refund("60", of="credit"), None, NOW)

    assert note.available_amount == 40
    assert (event.event_kind, event.amount, event.document_id) == (
        "credit_refunded",
        60,
        note.id,
    )


def test_more_than_is_unused_is_refused() -> None:
    with pytest.raises(InvalidAmount):
        refunds.take(_Locked(note=_note("10")), _refund("11", of="credit"), None, NOW)


@pytest.mark.usefixtures("_no_session")
def test_an_advance_gives_back_only_what_is_neither_used_nor_paid_back() -> None:
    advance = SimpleNamespace(
        status="paid",
        supplier=SUPPLIER,
        currency_code="NGN",
        paid_on=DAY,
        paid=Decimal(100),
        used=Decimal(30),
        refunded=Decimal(50),
    )
    locked = _Locked(advance=advance)

    with pytest.raises(InvalidAmount):
        refunds.take(locked, _refund("21", of="advance"), None, NOW)
    assert refunds.take(locked, _refund("20", of="advance"), None, NOW) == []
    assert advance.refunded == 70

    refunds.put_back(locked, _refund("20", of="advance"), None, NOW)
    assert advance.refunded == 50


def test_both_or_neither_is_refused() -> None:
    refund = _refund("1", of="credit")
    refund.advance = uuid.uuid4()

    with pytest.raises(InvalidTransition, match="one of the two"):
        refunds.take(_Locked(), refund, None, NOW)


def test_another_suppliers_credit_is_refused() -> None:
    refund = _refund("1", of="credit")
    refund.supplier = uuid.uuid4()

    with pytest.raises(InvalidTransition, match="another supplier"):
        refunds.take(_Locked(note=_note("10")), refund, None, NOW)


@pytest.mark.usefixtures("_no_session")
def test_reversing_a_credit_refund_says_it_is_no_longer_owed() -> None:
    value = SimpleNamespace(day=date(2026, 12, 28))

    (event,) = refunds.put_back(
        _Locked(note=_note("40")), _refund("60", of="credit"), value, NOW
    )

    assert (event.event_kind, event.amount) == ("credit_refund_reversed", -60)
    assert event.occurred_at.date() == date(2026, 12, 28)


def test_what_was_paid_back_is_not_left_of_an_advance() -> None:
    advance = SimpleNamespace(paid=Decimal(100), used=Decimal(10), refunded=Decimal(40))

    assert advance_left(advance) == Decimal(50)


def test_paid_ahead_of_an_order_leaves_out_what_was_paid_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []
    monkeypatch.setattr(match, "held_lines", stand_in(match.held_lines, lambda *_: []))
    db = SimpleNamespace(scalar=lambda query: asked.append(str(query)) or Decimal(60))

    _, total = match.billed_against(db, uuid.uuid4(), uuid.uuid4())

    assert total == 60 and "refunded" in asked[0]
