"""Payments payroll records, their entries and what the bank is told."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.money import Money
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import (
    EmployeeComponentInput,
    approve_payroll_run,
    calculate_employee_payroll,
    create_payroll_run,
    finalize_payroll_run,
    money_checks,
    pay,
    payment_actions,
    payment_commands,
    service,
    settlement_books,
)
from dotmac_payroll.models import (
    PayrollLiability,
    PayrollLiabilitySettlement,
    PayrollPayment,
    PayrollSettlementReversal,
)
from dotmac_payroll.records import PayPart
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.payroll_road import the_road
from tests.unit import test_payroll_service as base_tests

db = base_tests.db
_as_an_action = base_tests._as_an_action
_books_not_under_test = base_tests._books_not_under_test
NGN, NOW = base_tests.NGN, base_tests.NOW
_configured_payroll, _tenant = base_tests._configured_payroll, base_tests._tenant

ACCOUNT, RECEIVER = "ledger:deduction-payable", "authority:configured"


def _without_the_road(seen: SimpleNamespace):
    """The command road stood in for: the press's own rule, what it would book,
    then what it leaves for after. A refusal undoes all of it, a record already
    taken back is a repeat. Rights, locks and the ledger are the kernel's."""

    def run(ctx, command, value, key, right=None):
        mine, press = payment_commands.asked(ctx, command, right)
        with ctx.db.begin_nested():
            locked = [
                ctx.db.get(model, found)
                for model, ids in mine.find(ctx.db, ctx.tenant_id, value).items()
                for found in ids
            ]
            if mine.move is not None:
                held = ctx.db.get(PayrollPayment, value.record_id)
                if held is not None and held.status == mine.move.end:
                    return None
            with the_road(ctx.db, *locked):
                rows = mine.rule(None, value, ctx.now)
                ctx.db.add_all(rows)
            if mine.booking.reverses:
                seen.reversed.append(value.record_id)
            elif entry := mine.booking.entry(None, value, rows[0]):
                seen.entries.append(entry.lines)
            for step in press.after:
                step()
        return None

    return run


@pytest.fixture
def books(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The bank and the ledger, standing in: what they were told is kept."""
    seen = SimpleNamespace(
        entries=[], reversed=[], notes=[], cash=uuid4(), held=None, noted=False
    )

    def note(*args: object, **more: object) -> None:
        seen.notes.append(args)

    bank = SimpleNamespace(
        account=lambda *a: (seen.cash, "NGN"),
        out=note,
        came_in=note,
        back=note,
        held=lambda *a: seen.held,
        noted=lambda *a: seen.noted,
    )
    monkeypatch.setattr(settlement_books, "_bank", lambda: bank)
    monkeypatch.setattr(payment_commands, "run", _without_the_road(seen))
    monkeypatch.setattr(pay, "_record", stand_in(pay._record, lambda *a, **k: None))
    return seen


def _owed(db: Session) -> tuple[SimpleNamespace, PayrollLiability]:
    tenant = _tenant(db)
    base, _, deduction, *_ = _configured_payroll(db, tenant.id)
    run = create_payroll_run(
        db,
        tenant_id=tenant.id,
        run_ref="PAYRUN-PAY",
        period_start=date(2026, 7, 1),
        period_end=date(2026, 7, 31),
        currency=NGN,
        created_by_id=uuid4(),
        created_at=NOW,
    )
    calculate_employee_payroll(
        db,
        tenant_id=tenant.id,
        run_id=run.id,
        employee_ref="employee:opaque-1",
        proration_factor=Decimal("1"),
        inputs=(
            EmployeeComponentInput(
                component_id=base.id,
                amount=Money.of("1000", NGN),
                evidence_ref="compensation:1",
            ),
            EmployeeComponentInput(
                component_id=deduction.id,
                amount=Money.of("100", NGN),
                evidence_ref="tax-determination:1",
            ),
        ),
        calculated_at=NOW,
    )
    approve_payroll_run(
        db, tenant_id=tenant.id, run_id=run.id, approved_by_id=uuid4(), approved_at=NOW
    )
    finalize_payroll_run(
        db,
        tenant_id=tenant.id,
        run_id=run.id,
        finalized_by_id=uuid4(),
        finalized_at=NOW,
    )
    owed = db.scalar(
        select(PayrollLiability).where(
            PayrollLiability.run_id == run.id,
            PayrollLiability.liability_account_ref == ACCOUNT,
        )
    )
    ctx = SimpleNamespace(
        db=db,
        tenant_id=tenant.id,
        actor_id=str(uuid4()),
        now=NOW,
        can=lambda code: True,
    )
    return ctx, owed


def _pay(ctx, owed, amount: str, reference: str, payment_id=None):
    return settlement_books.record_statutory(
        ctx,
        payment_id or uuid4(),
        ACCOUNT,
        RECEIVER,
        uuid4(),
        date(2026, 8, 5),
        reference,
        [(owed.id, Decimal(amount))],
        "key",
    )


def test_a_statutory_payment_is_one_balanced_entry_and_once(db, books) -> None:
    ctx, owed = _owed(db)
    first = _pay(ctx, owed, "100", "REF-1")
    again = _pay(ctx, owed, "100", "REF-1", first.id)
    assert again.id == first.id
    assert len(books.entries) == len(books.notes) == 1
    lines = books.entries[0]
    assert sum(x.debit for x in lines) == sum(x.credit for x in lines) == 100
    assert owed.amount_settled == 100


def test_never_more_than_is_open(db, books) -> None:
    ctx, owed = _owed(db)
    with pytest.raises(pay.Refused):
        _pay(ctx, owed, "101", "REF-1")
    assert books.entries == []


def test_freed_money_is_used_first_and_holds_its_payment(db, books) -> None:
    ctx, owed = _owed(db)
    first = _pay(ctx, owed, "100", "REF-1")
    with the_road(db, owed, first):
        settlement_books.free_statutory(db, ctx.tenant_id, owed.id, uuid4(), NOW.date())
    assert (first.unused, owed.amount_settled) == (100, 0)
    assert len(books.entries) == 1  # freeing books nothing
    second = _pay(ctx, owed, "100", "REF-2")
    assert (second.amount, first.unused) == (0, 0)
    assert len(books.entries) == 1
    with pytest.raises(pay.Refused, match="used by a later one"):
        settlement_books.take_back_statutory(
            ctx, first.id, date(2026, 8, 6), "mistake", False, "k"
        )
    settlement_books.take_back_statutory(
        ctx, second.id, date(2026, 8, 6), "mistake", False, "k"
    )
    assert (first.unused, owed.amount_settled) == (100, 0)


def test_the_note_of_a_statutory_payment_names_no_person(db, books) -> None:
    ctx, owed = _owed(db)
    _pay(ctx, owed, "100", "REF-1")
    assert "employee:" not in repr(books.notes) + repr(books.entries)


def test_a_settlement_without_a_payment_is_refused(db, books) -> None:
    ctx, owed = _owed(db)
    with pytest.raises(service.PayrollRuleViolation, match="names the payment"):
        service.record_liability_settlement(
            db,
            tenant_id=ctx.tenant_id,
            liability_id=owed.id,
            amount=Money.of("1", NGN),
            settlement_ref="old-road",
            evidence_ref="REF",
            recorded_by_id=uuid4(),
            recorded_at=NOW,
        )


def test_the_same_press_with_other_amounts_is_refused(db, books) -> None:
    ctx, owed = _owed(db)
    first = _pay(ctx, owed, "60", "REF-1")
    with pytest.raises(pay.Refused, match="recorded differently"):
        _pay(ctx, owed, "40", "REF-1", first.id)
    assert len(books.entries) == 1


def test_a_day_that_has_not_come_is_refused(db, books) -> None:
    ctx, owed = _owed(db)
    with pytest.raises(pay.Refused, match="not come yet"):
        settlement_books.record_statutory(
            ctx,
            uuid4(),
            ACCOUNT,
            RECEIVER,
            uuid4(),
            date(2999, 1, 1),
            "REF-1",
            [(owed.id, Decimal("100"))],
            "key",
        )


def test_a_true_return_is_taken_back_though_the_line_is_matched(db, books) -> None:
    ctx, owed = _owed(db)
    first = _pay(ctx, owed, "100", "REF-1")
    books.held = "A bank line is matched with it. Undo the match first."
    with pytest.raises(pay.Refused, match="matched"):
        settlement_books.take_back_statutory(
            ctx, first.id, date(2026, 8, 6), "mistake", False, "k"
        )
    settlement_books.take_back_statutory(
        ctx, first.id, date(2026, 8, 6), "returned", True, "k"
    )
    assert (first.status, owed.amount_settled) == ("reversed", 0)
    assert books.reversed == [first.id]


def test_a_payment_the_bank_has_no_note_of_is_told_again(db, books) -> None:
    ctx, owed = _owed(db)
    _pay(ctx, owed, "100", "REF-1")
    assert settlement_books.note_again(db, ctx.tenant_id, datetime.now(UTC)) == 1
    books.noted = True
    assert settlement_books.note_again(db, ctx.tenant_id, datetime.now(UTC)) == 0


def _salaries_by_hand(db, monkeypatch, standing: str = "paid by hand"):
    """One net-pay part, recorded as paid by hand."""
    ctx, owed = _owed(db)
    net = db.scalar(
        select(PayrollLiability).where(
            PayrollLiability.run_id == owed.run_id,
            PayrollLiability.liability_key == "employee-net-pay",
        )
    )
    part = PayPart(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        liability_id=net.id,
        amount=net.amount,
        made_at=NOW,
    )
    db.add(part)
    db.flush()
    released: list[object] = []
    guard = SimpleNamespace(
        claim=lambda *a: None,
        release=lambda ctx, kind, item, why, day: released.append(item),
        standing=lambda *a: standing,
    )
    monkeypatch.setattr(pay, "_guard", lambda: guard)
    monkeypatch.setattr(
        pay,
        "_part",
        stand_in(pay._part, lambda *a: (part, net, SimpleNamespace(id=uuid4()))),
    )
    payment = settlement_books.record_salaries(
        ctx, uuid4(), [part.id], uuid4(), date(2026, 8, 5), "REF-S", True, "key"
    )
    return ctx, payment, part, net, released


def test_salaries_noted_by_mistake_are_undone_whole(db, books, monkeypatch) -> None:
    ctx, payment, part, net, released = _salaries_by_hand(db, monkeypatch)
    assert part.settlement_id is not None
    settlement_books.take_back_salaries(
        ctx, payment.id, date(2026, 8, 6), "mistake", "k"
    )
    assert (payment.status, part.settlement_id, net.amount_settled) == (
        "reversed",
        None,
        0,
    )
    assert released == [part.id]
    assert payment.reverse_reason == "mistake"


def test_salaries_of_a_bank_file_are_not_undone_whole(db, books, monkeypatch) -> None:
    ctx, payment, *_ = _salaries_by_hand(db, monkeypatch, standing="paid")
    with pytest.raises(pay.Refused, match="bank file"):
        settlement_books.take_back_salaries(
            ctx, payment.id, date(2026, 8, 6), "mistake", "k"
        )


@pytest.mark.parametrize(
    "press",
    [
        lambda ctx, key: settlement_books.part_returned(
            ctx, uuid4(), date(2026, 8, 6), "Returned", key
        ),
        lambda ctx, key: settlement_books.take_back_statutory(
            ctx, uuid4(), date(2026, 8, 6), "mistake", False, key
        ),
        lambda ctx, key: settlement_books.take_back_salaries(
            ctx, uuid4(), date(2026, 8, 6), "mistake", key
        ),
    ],
    ids=["part_returned", "statutory", "salaries"],
)
def test_taking_back_sends_the_callers_key(monkeypatch, press) -> None:
    sent: list[Key] = []
    monkeypatch.setattr(
        payment_commands,
        "run",
        lambda ctx, command, value, key, right=None: sent.append(key),
    )
    press(SimpleNamespace(), "the-press")
    assert sent == [Key("form", "the-press")]


def test_payments_are_locked_in_the_one_order(monkeypatch) -> None:
    ids = sorted((uuid4() for _ in range(3)), key=str)
    locked: list[object] = []
    monkeypatch.setattr(
        settlement_books, "_payment", lambda db, tenant, one: locked.append(one)
    )
    settlement_books._lock_payments(None, uuid4(), [ids[2], ids[0], ids[1], ids[2]])
    assert locked == ids


def test_the_check_names_a_payment_that_does_not_add_up(db, books, monkeypatch) -> None:
    ctx, owed = _owed(db)
    payment = _pay(ctx, owed, "100", "REF-1")
    entry = ["J-1"]
    monkeypatch.setattr(money_checks, "has_books", lambda: True)
    monkeypatch.setattr(
        money_checks,
        "bound_ledger",
        lambda: SimpleNamespace(booked=lambda *a, **k: entry[0]),
    )
    assert money_checks._wrong(db, ctx.tenant_id) == ()
    entry[0] = None
    assert [r.record for r in money_checks._wrong(db, ctx.tenant_id)] == [
        str(payment.id)
    ]
    entry[0], payment.unused = "J-1", Decimal("1")
    assert len(money_checks._wrong(db, ctx.tenant_id)) == 1


@pytest.mark.parametrize(
    ("rights", "how", "refusal"),
    [
        (frozenset(), "mistake", "right to pay salaries"),
        (frozenset({"payroll.run.pay"}), "returned", "one by one"),
    ],
)
def test_who_may_take_salaries_back_and_how(rights, how, refusal) -> None:
    held = SimpleNamespace(kind=settlement_books.SALARIES, tenant_id=uuid4())
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda *a: held), can=lambda code: code in rights
    )
    values = {"came_back": "2026-08-06", "how": how, "why": "x"}
    with pytest.raises(DomainError, match=refusal):
        payment_actions._take_back(ctx, str(uuid4()), values)


def test_a_part_noted_paid_before_payments_comes_back_by_command(
    db, books, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No payment and no entry: the part is owed again, and nothing is booked."""
    ctx, owed = _owed(db)
    with the_road(db, owed):
        old = PayrollLiabilitySettlement(
            tenant_id=ctx.tenant_id,
            liability_id=owed.id,
            amount=Decimal("40"),
            settlement_ref="part:old",
            evidence_ref="REF",
            recorded_by_id=uuid4(),
            recorded_at=NOW,
        )
        db.add(old)
        db.flush()
        part = PayPart(
            tenant_id=ctx.tenant_id,
            liability_id=owed.id,
            amount=Decimal("40"),
            settlement_id=old.id,
            made_at=NOW,
        )
        db.add(part)
        owed.amount_settled, owed.status = Decimal("40"), "partial"
    slip = SimpleNamespace(id=uuid4())
    monkeypatch.setattr(
        pay, "_part", stand_in(pay._part, lambda *a: (part, owed, slip))
    )
    monkeypatch.setattr(pay, "_guard", lambda: None)
    pay.take_back(ctx, part.id, "noted by mistake", date(2026, 8, 6))
    assert (part.settlement_id, owed.amount_settled) == (None, 0)
    assert books.entries == books.reversed == []
    kept = db.scalar(select(PayrollSettlementReversal))
    assert kept.settlement_id == old.id
    assert kept.reason == "noted by mistake (came back on 2026-08-06)"
