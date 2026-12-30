"""What takes back something the books already hold follows it (K1-K3, M1, M2).
Made-up data only."""

# ruff: noqa: F811 - the imported fixture is the argument
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_accounting import commands, kept, models
from dotmac_accounting import ledger as port
from dotmac_accounting.contracts import (
    AccountClass,
    AccountKind,
    CreateAccount,
    CreateAccountCategory,
    NormalBalance,
)
from dotmac_accounting.service import create_account, create_account_category
from dotmac_billing import money_commands
from dotmac_kernel import booking
from dotmac_kernel.booking import KeptOrder, kept_not_sent
from dotmac_kernel.models import BookingOrder, BookingOrderSent
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import select

from tests.unit.test_accounting_service import _chart_and_period, db  # noqa: F401

DAY = date(2026, 8, 5)


@pytest.fixture(autouse=True)
def no_own_lists(monkeypatch) -> None:
    monkeypatch.setattr(booking, "_OWN_LISTS", {})
    monkeypatch.setattr(booking, "_OWN_ENDED", {})


def _account(db, scope, code, category, side):
    return create_account(
        db,
        scope=scope,
        command=CreateAccount(
            code=code,
            name=code,
            category_id=category.id,
            kind=AccountKind.POSTING,
            normal_balance=side,
        ),
    )


def _books(db, monkeypatch):
    """Cash with an opening balance, income, and the opening account."""
    scope, cash, capital, _period = _chart_and_period(db)
    revenue = create_account_category(
        db,
        scope=scope,
        command=CreateAccountCategory("income", "Income", AccountClass.REVENUE),
    )
    income = _account(db, scope, "4000", revenue, NormalBalance.CREDIT)
    opened = models.OpeningSet(
        tenant_id=scope.tenant_id,
        account_set="all",
        as_of=date(2026, 8, 31),
        currency_code="NGN",
        exchange_rate=Decimal("1"),
        status="booked",
    )
    db.add(opened)
    db.flush()
    db.add(
        models.OpeningLine(
            tenant_id=scope.tenant_id,
            set_id=opened.id,
            account_id=cash.id,
            debit=Decimal("100"),
            credit=Decimal("0"),
        )
    )
    db.flush()
    monkeypatch.setattr(
        port, "named_account", stand_in(port.named_account, lambda *_: capital.id)
    )
    return scope, cash, capital, income


def _said(cash, income, amount="100"):
    return {
        "day": DAY.isoformat(),
        "currency": "NGN",
        "rate": "1",
        "lines": [
            [str(cash.id), amount, "0", [], []],
            [str(income.id), "0", amount, [], []],
        ],
    }


def _mark(db, tenant_id, owner, order_id, part):
    db.add(
        BookingOrderSent(tenant_id=tenant_id, owner=owner, order_id=order_id, part=part)
    )
    db.flush()


@pytest.mark.parametrize(
    ("part", "here", "opening"),
    [("here", True, False), ("open", True, True), (None, False, False)],
)
def test_k1_a_payment_taken_back_follows_the_payment(db, part, here, opening) -> None:
    tenant_id = uuid.uuid4()
    payment = uuid.uuid4()
    entry = {"day": DAY.isoformat(), "currency": "NGN", "lines": []}
    first = BookingOrder(
        tenant_id=tenant_id,
        owner="payables",
        kind="supplier_payment",
        document_id=payment,
        entry=entry,
        actor_ref="user:a",
    )
    db.add(first)
    db.flush()
    _mark(db, tenant_id, "payables", first.id, "book")
    if part:
        _mark(db, tenant_id, "payables", first.id, part)
    db.add(
        BookingOrder(
            tenant_id=tenant_id,
            owner="payables",
            kind="supplier_payment_reversal",
            document_id=payment,
            entry=entry,
            actor_ref="user:a",
        )
    )
    db.flush()
    (order,) = kept_not_sent(db, tenant_id)
    assert (order.here, order.opening) == (here, opening)
    assert order.takes_back == (first.id,)


def test_m1_the_opening_stood_on_its_own_accounts(db, monkeypatch) -> None:
    scope, cash, capital, income = _books(db, monkeypatch)
    lines = (
        booking.Line(cash.id, credit=Decimal("100")),
        booking.Line(income.id, debit=Decimal("100")),
    )
    found = port.onto_the_opening(db, scope.tenant_id, lines)
    assert [line.account_id for line in found] == [cash.id, capital.id]
    nothing_opened = (booking.Line(income.id, debit=Decimal("1")),)
    assert port.onto_the_opening(db, scope.tenant_id, nothing_opened) is None


def _press(db, monkeypatch, tenant_id, order):
    calls: list = []
    monkeypatch.setattr(kept, "has_books", lambda: True)
    monkeypatch.setattr(
        kept,
        "bound_ledger",
        lambda: SimpleNamespace(catalogues=None, booked=lambda db, **kw: None),
    )
    monkeypatch.setattr(kept, "kept_not_sent", lambda db, t: [order])
    monkeypatch.setattr(kept, "write_audit_event", lambda db, **kw: None)
    monkeypatch.setattr(commands, "standing_entry", lambda db, t, o: None)
    monkeypatch.setattr(commands, "open_day", lambda db, t, day: day)
    monkeypatch.setattr(commands, "books_nothing", lambda db, t, value: False)
    monkeypatch.setattr(kept, "run_together", lambda ctx, found: calls.extend(found))
    ctx = SimpleNamespace(db=db, tenant_id=tenant_id, actor_id=str(uuid.uuid4()))
    done = kept.book_kept(ctx)
    return done, calls


@pytest.mark.parametrize("left_open", [True, False])
def test_k2_k3_an_item_taken_back_later(db, monkeypatch, left_open) -> None:
    scope, cash, capital, income = _books(db, monkeypatch)
    order = KeptOrder(
        "payroll",
        uuid.uuid4(),
        "run",
        uuid.uuid4(),
        _said(cash, income),
        "end",
        date(2026, 8, 20),
    )
    if left_open:
        _mark(db, scope.tenant_id, "payroll", order.order_id, "open")
    done, calls = _press(db, monkeypatch, scope.tenant_id, order)
    sent = db.scalars(
        select(BookingOrderSent).where(BookingOrderSent.part == "end")
    ).all()
    if not left_open:
        # it came to nobody's books: it stays listed
        assert (done["reversed"], calls, sent) == (0, [], [])
        return
    # booked although the books began later, the income of before on the opening
    ((_command, value, _key),) = calls
    assert value.document_kind == "run_opening_back"
    assert {(x.account_id, x.debit, x.credit) for x in value.entry.lines} == {
        (cash.id, Decimal("0"), Decimal("100")),
        (capital.id, Decimal("100"), Decimal("0")),
    }
    assert done["reversed"] == 1
    assert len(sent) == 1


@pytest.mark.parametrize(("mark", "stands"), [("here", "books"), ("open", "opening")])
def test_m2_a_voided_credit_note_follows_its_invoice(monkeypatch, mark, stands) -> None:
    invoice, note, voided = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    back = {voided: note, note: invoice}
    monkeypatch.setattr(
        money_commands, "_taken_back", lambda db, t, group: back.get(group)
    )
    monkeypatch.setattr(
        money_commands,
        "_booked_here",
        stand_in(money_commands._booked_here, lambda *_: False),
    )

    class Found(list):
        def all(self):
            return list(self)

    class Marks:
        """The one mark is the invoice's; no posting consequence is kept."""

        def scalars(self, query):
            asked = [v for v in query.compile().params.values() if isinstance(v, list)]
            marked = "booking_orders_sent" in str(query) and any(
                invoice in value for value in asked
            )
            return Found([mark] if marked else [])

    assert money_commands._stands(Marks(), uuid.uuid4(), voided)[0] == stands
