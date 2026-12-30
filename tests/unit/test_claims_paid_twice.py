"""Paid in another application above what is approved here: owed back, once
(D-1925). Not run.

SQLite, so no lock between two at once: the order of the locks is what is
asked. The ledger and banking's record of payments are stand-ins.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from dotmac_approvals import DecisionAction
from dotmac_expenses import (
    ClaimStatus,
    bank_pay,
    booking_claims,
    claim_received,
    money,
)
from dotmac_expenses.claim_records import ClaimAnswerShare
from dotmac_expenses.contracts import (
    ApprovedLineAmount,
    Conflict,
    InvalidLifecycle,
)
from dotmac_expenses.models import (
    CashAdvance,
    ClaimLiability,
    ExpenseCategory,
    ExpenseClaim,
)
from dotmac_expenses.money_settings import (
    ADVANCE_ACCOUNT,
    OWED_ACCOUNT,
    VAT_ACCOUNT,
)
from dotmac_kernel import action_preview
from dotmac_kernel.booking import bind_ledger
from dotmac_kernel.config import settings
from dotmac_kernel.lists import STAFF, ListContext
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.test_claims_received_receipts import (
    _claim_of,
    _file,
    _files,
    _hand_in,
    _needing,
    _sent,
    _typed,
)
from tests.unit.test_expense_claim_received_flow import (
    VAT,
    _line,
    _match,
    _take,
    _world,
)
from tests.unit.test_expenses_approvals import (
    BOLA,
    FIONA,
    NOW,
    TENANT,
    Organisation,
    _submit,
    _vote,
    db,
    org,
)
from tests.unit.test_expenses_money import ACCOUNTS, _Books

__all__ = ["_files", "_world", "db", "org"]

BANK, COST = uuid.uuid4(), uuid.uuid4()
ADVANCES = ACCOUNTS[ADVANCE_ACCOUNT.key]
OWED = ACCOUNTS[OWED_ACCOUNT.key]
DAY = NOW.date()
LEFT = f"{claim_received.PAID_TWICE}: 100.00 is not recorded yet"


class _Bank:
    """Banking's record of what was paid by hand."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def claim(self, ctx: Any, kind: str, *a: Any) -> None:
        self.calls.append(("claim", kind))

    def paid_out(self, ctx: Any, kind: str, *a: Any, **k: Any) -> None:
        self.calls.append(("paid_out", kind))

    def release(self, ctx: Any, kind: str, *a: Any) -> None:
        self.calls.append(("release", kind))

    def received(self, *a: Any, **k: Any) -> None:
        pass

    def standing(self, *a: Any) -> None:
        return None

    def left_choices(self, *a: Any, **k: Any) -> list[Any]:
        return []


@pytest.fixture
def bank() -> _Bank:
    return _Bank()


@pytest.fixture
def books(monkeypatch: pytest.MonkeyPatch, bank: _Bank) -> Iterator[_Books]:
    ledger = _Books()
    bind_ledger(ledger)
    monkeypatch.setattr(money, "_paid_once", bank)
    monkeypatch.setattr(money, "_person", lambda ctx: uuid.UUID(ctx.actor_id))
    monkeypatch.setattr(money, "_allowed", lambda ctx, _: uuid.UUID(ctx.actor_id))
    monkeypatch.setattr(money, "holders", lambda *a: ())
    for module in (money, booking_claims):
        monkeypatch.setattr(module, "account_of", lambda db, t, s: ACCOUNTS[s.key])
    monkeypatch.setattr(money, "_next_number", lambda *a, **k: "ADV-1")
    monkeypatch.setattr(money, "listed_accounts", lambda *a, **k: [(str(BANK), "B")])
    monkeypatch.setattr(booking_claims, "resolve", lambda *a, **k: "none")
    monkeypatch.setattr(booking_claims, "document_rate", lambda *a, **k: Decimal(1500))
    yield ledger
    bind_ledger(None)


def _ctx(db: Session, person: uuid.UUID = FIONA) -> ListContext:
    return ListContext(db, TENANT, None, str(person), NOW, audience=STAFF)


def _costed(db: Session) -> None:
    for category in db.scalars(select(ExpenseCategory)):
        category.expense_account_id = COST
    db.flush()


def _paid_here(db: Session, org: Organisation, *, pay: bool = True) -> ExpenseClaim:
    """A claim typed here, approved, and paid."""
    claim = _typed(db, _file())
    _costed(db)
    _submit(db, org, claim)
    _vote(db, org, claim, BOLA)
    if pay:
        money.pay_claim_by_hand(
            _ctx(db), claim.id, from_account_id=BANK, day=DAY, reference="T-1"
        )
    return claim


def _paid_there(db: Session, lines: int = 1, **said: Any) -> tuple[Any, ExpenseClaim]:
    """A received claim handed in, then said paid there, then its receipts
    arrive: the first is the content the typed claim has."""
    names = [f"f{number}" for number in range(1, lines + 1)]
    category = _needing(db, "warn")
    row = _sent(db, category, *names, files=[], **said)
    _costed(db)
    assert _hand_in(db, row), row.waits
    _sent(db, category, *names, answered="paid", said_here=True, **said)
    row.files_taken = {
        name: str(_file() if name == "f1" else _file(name[-1] * 64)) for name in names
    }
    db.flush()
    return row, _claim_of(db, row)


def _lowered(claim: ExpenseClaim) -> tuple[ApprovedLineAmount, ...]:
    first = min(claim.lines, key=lambda x: x.sequence)
    return (ApprovedLineAmount(first.id, Decimal(0), "paid already"),)


def _record(db: Session, row: Any) -> CashAdvance:
    return money.record_paid_above(
        _ctx(db),
        row.id,
        from_account_id=BANK,
        day=DAY,
        reference="T-2",
    )


def test_all_of_it_double_it_is_rejected_and_owed_once(
    db: Session,
    org: Organisation,
    books: _Books,
    bank: _Bank,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    typed = _paid_here(db, org)
    before = dict(books.standing)
    row, theirs = _paid_there(db)
    with pytest.raises(InvalidLifecycle, match="line 1 to nothing, or reject"):
        _vote(db, org, theirs, FIONA)
    answered = db.get(ClaimAnswerShare, row.id).state
    _vote(db, org, theirs, FIONA, DecisionAction.REJECT, reason="paid already")
    assert theirs.status == ClaimStatus.REJECTED
    assert row.waits == LEFT
    # nothing is answered: "refused" would let it be paid a third time
    claim_received.answer_one(db, row)
    db.flush()
    assert db.get(ClaimAnswerShare, row.id).state == answered != "refused"

    asked: list[str] = []
    lock, claim = claim_received.lock_paid_there, money._claim
    monkeypatch.setattr(
        claim_received,
        "lock_paid_there",
        lambda *a: asked.append("received") or lock(*a),
    )
    monkeypatch.setattr(
        money, "_claim", lambda *a, **k: asked.append("claim") or claim(*a, **k)
    )
    debt = _record(db, row)
    # the received claim is held first, so a second press waits and finds it
    assert asked[:2] == ["received", "claim"]
    assert debt.id == claim_received.debt_id(row.id)
    assert (debt.kind, debt.status) == ("paid_twice", "paid_out")
    assert row.waits is None
    assert bank.calls[-2:] == [
        ("claim", money.ADVANCE_SOURCE),
        ("paid_out", money.ADVANCE_SOURCE),
    ]
    with pytest.raises(Conflict, match="recorded already"):
        _record(db, row)
    assert books.balance(ADVANCES) == Decimal("100.00")
    assert books.balance(BANK) == Decimal("-200.00")
    assert books.balance(COST) == Decimal("100.00")
    assert books.balance(OWED) == 0
    # the typed claim's entries are as they were
    assert all(books.standing[key] == entry for key, entry in before.items())
    assert typed.status == ClaimStatus.APPROVED

    money.undo_advance_payment(_ctx(db), debt.id, reason="mistake", day=DAY)
    assert debt.status == "cancelled"  # never "approved": no bank file pays it
    assert debt.id not in bank_pay._advances_waiting(db, TENANT)
    assert row.waits == LEFT
    assert books.balance(ADVANCES) == 0
    again = _record(db, row)
    assert (again.id, again.status) == (debt.id, "paid_out")
    assert again.id not in bank_pay._advances_waiting(db, TENANT)
    assert books.balance(ADVANCES) == Decimal("100.00")


def test_one_line_of_three_is_taken_off_and_owed(
    db: Session, org: Organisation, books: _Books
) -> None:
    _paid_here(db, org)
    row, theirs = _paid_there(db, lines=3)
    with pytest.raises(InvalidLifecycle, match="lower line 1 to nothing") as refused:
        _vote(db, org, theirs, FIONA)
    assert "reject" not in str(refused.value)
    with pytest.raises(InvalidLifecycle, match="paid already"):
        _vote(db, org, theirs, FIONA, DecisionAction.REJECT, reason="twice")
    _vote(db, org, theirs, FIONA, approved_lines=_lowered(theirs))
    assert theirs.status == ClaimStatus.APPROVED
    assert row.waits == LEFT
    money.pay_claim_by_hand(
        _ctx(db), theirs.id, from_account_id=BANK, day=DAY, reference="T-3"
    )
    _record(db, row)
    assert books.balance(ADVANCES) == Decimal("100.00")
    assert books.balance(COST) == Decimal("300.00")  # one typed, two of theirs
    assert books.balance(BANK) == Decimal("-400.00")


def test_the_typed_one_not_paid_is_as_before(
    db: Session, org: Organisation, books: _Books
) -> None:
    _paid_here(db, org, pay=False)
    row, theirs = _paid_there(db)
    _vote(db, org, theirs, FIONA)
    assert theirs.status == ClaimStatus.APPROVED
    assert row.waits is None


def test_set_off_in_part_is_taken_back_first(
    db: Session, org: Organisation, books: _Books
) -> None:
    typed = _paid_here(db, org, pay=False)
    owed = db.scalar(select(ClaimLiability).where(ClaimLiability.claim_id == typed.id))
    owed.amount_settled, owed.status = Decimal(60), "partially_settled"
    db.flush()
    _, theirs = _paid_there(db)
    for vote in (DecisionAction.APPROVE, DecisionAction.REJECT):
        with pytest.raises(InvalidLifecycle):
            _vote(db, org, theirs, FIONA, vote, reason="twice")
    assert claim_received.why_double(db, TENANT, theirs.id) == (
        claim_received.TAKE_BACK_FIRST
    )


def test_another_persons_claim_takes_nothing_off(
    db: Session, org: Organisation, books: _Books
) -> None:
    typed = _paid_here(db, org)
    typed.claimant_party_id = uuid.uuid4()
    db.flush()
    row, theirs = _paid_there(db)
    _vote(db, org, theirs, FIONA)
    assert theirs.status == ClaimStatus.APPROVED
    assert row.waits is None


def test_the_typed_payment_comes_back_and_the_debt_is_set_off(
    db: Session, org: Organisation, books: _Books
) -> None:
    typed = _paid_here(db, org)
    row, theirs = _paid_there(db, lines=3)
    _vote(db, org, theirs, FIONA, approved_lines=_lowered(theirs))
    debt = _record(db, row)
    money.undo_claim_payment(_ctx(db), typed.id, reason="returned", day=DAY)
    # theirs holds the receipt still: no money goes out for the typed one
    assert claim_received.why_not_paid_twice(db, TENANT, typed.id)
    money.use_advance(_ctx(db), debt.id, typed.id)  # no money moves
    assert debt.status == "settled"
    assert books.balance(ADVANCES) == 0
    assert books.balance(OWED) == Decimal("-200.00")  # theirs, still to pay
    assert books.balance(BANK) == Decimal("-100.00")


def test_another_currency_is_owed_at_the_rate_of_the_day(
    db: Session, org: Organisation, books: _Books
) -> None:
    _paid_here(db, org)
    row, theirs = _paid_there(db, currency="USD")
    _vote(db, org, theirs, FIONA, DecisionAction.REJECT, reason="paid already")
    debt = _record(db, row)
    assert (debt.currency_code, debt.rate) == ("USD", Decimal("1500.000000"))
    assert books.balance(ADVANCES) == Decimal("150000.00")
    assert books.standing[("advance", debt.payment_id)].currency == "USD"


def test_not_more_than_was_paid_above_and_not_before_it_is_decided(
    db: Session, org: Organisation, books: _Books
) -> None:
    _paid_here(db, org)
    row, theirs = _paid_there(db)
    with pytest.raises(InvalidLifecycle, match="approve or reject"):
        _record(db, row)
    _vote(db, org, theirs, FIONA, DecisionAction.REJECT, reason="paid already")
    assert _record(db, row).amount == Decimal("100.00")  # not asked, worked out


def _left(amount: str) -> str:
    return f"{claim_received.PAID_TWICE}: {amount} is not recorded yet"


def _three_one_lowered(
    db: Session, org: Organisation, books: _Books
) -> tuple[Any, ExpenseClaim]:
    """300.00 paid there, 200.00 of it approved here."""
    _paid_here(db, org)
    row, theirs = _paid_there(db, lines=3)
    _vote(db, org, theirs, FIONA, approved_lines=_lowered(theirs))
    return row, theirs


def _take_approval_back(db: Session, claim: ExpenseClaim) -> None:
    money.cancel_approved_claim(_ctx(db), claim.id, reason="wrong", day=DAY)


def test_approval_taken_back_before_the_press_all_of_it_is_owed(
    db: Session, org: Organisation, books: _Books
) -> None:
    row, theirs = _three_one_lowered(db, org, books)
    assert row.waits == LEFT
    _take_approval_back(db, theirs)
    assert theirs.status == ClaimStatus.APPROVAL_WITHDRAWN
    assert row.waits == _left("300.00")
    debt = _record(db, row)
    assert (debt.amount, row.waits) == (Decimal("300.00"), None)
    assert books.balance(ADVANCES) == Decimal("300.00")
    assert [key[0] for key in books.standing].count("advance") == 1


def test_approval_taken_back_after_the_press_the_rest_is_said(
    db: Session, org: Organisation, books: _Books
) -> None:
    row, theirs = _three_one_lowered(db, org, books)
    debt = _record(db, row)
    _take_approval_back(db, theirs)
    said = f"{_left('200.00')}: take back {debt.reference} first, then record it whole"
    assert row.waits == said
    with pytest.raises(Conflict, match=said.replace(".", r"\.")):
        _record(db, row)
    money.undo_advance_payment(_ctx(db), debt.id, reason="whole", day=DAY)
    assert row.waits == _left("300.00")
    _record(db, row)
    assert row.waits is None
    assert books.balance(ADVANCES) == Decimal("300.00")  # all paid there


def test_settled_undone_and_written_down_all_of_it_is_owed(
    db: Session, org: Organisation, books: _Books
) -> None:
    row, theirs = _three_one_lowered(db, org, books)
    money.pay_claim_by_hand(
        _ctx(db), theirs.id, from_account_id=BANK, day=DAY, reference="T-3"
    )
    money.undo_claim_payment(_ctx(db), theirs.id, reason="returned", day=DAY)
    _take_approval_back(db, theirs)
    assert theirs.status == ClaimStatus.APPROVED  # written down to nothing
    assert row.waits == _left("300.00")
    assert _record(db, row).amount == Decimal("300.00")


def test_the_preview_says_who_owes_and_a_changed_approval_is_shown_anew(
    db: Session,
    org: Organisation,
    books: _Books,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "session_hash_secret", "s" * 48)
    row, theirs = _three_one_lowered(db, org, books)
    values = {
        "pay_from": str(BANK),
        "payment_date": DAY.isoformat(),
        "payment_reference": "T-2",
    }

    def press(seal: str) -> Any:
        ctx = _ctx(db)
        # asked to show, it is raised on the way in: caught around all of it
        with (
            pytest.raises(action_preview.PreviewAsked) as seen,
            action_preview.asking(seal),
            action_preview.calculated(
                ctx,
                "paid_above",
                str(row.id),
                values,
                claim_received._paid_above_works,
            ),
        ):
            claim_received.paid_above(ctx, row.id, values)
        return seen.value

    before = dict(books.standing)
    shown = press("").preview
    said = dict(shown.worked.rows)
    assert said["Owes it back"] == "Ada"
    assert said["Claim"] == f"{row.number} from {row.application}"
    assert (said["Paid there"], said["Approved here"], said["Owed back"]) == (
        "NGN 300.00",
        "NGN 200.00",
        "NGN 100.00",
    )
    assert said["Booked"] == f"Dr {ADVANCE_ACCOUNT.label}, Cr B"
    assert books.standing == before
    assert db.get(CashAdvance, claim_received.debt_id(row.id)) is None

    _take_approval_back(db, theirs)
    again = press(shown.seal)
    assert again.differs
    assert dict(again.preview.worked.rows)["Owed back"] == "NGN 300.00"
    assert db.get(CashAdvance, claim_received.debt_id(row.id)) is None


def test_approved_with_vat_then_paid_there_cost_and_vat_stand_once(
    db: Session,
    org: Organisation,
    books: _Books,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    VAT[0] = "immediate"
    monkeypatch.setattr(booking_claims, "resolve", lambda *a, **k: "immediate")
    monkeypatch.setattr(booking_claims, "_TAX", [])
    typed = _typed(db, _file())
    typed.lines[0].tax_amount = Decimal("7.50")
    _costed(db)
    _submit(db, org, typed)
    _vote(db, org, typed, BOLA)
    money.pay_claim_by_hand(
        _ctx(db), typed.id, from_account_id=BANK, day=DAY, reference="T-1"
    )
    category = _needing(db, "warn")
    lines = [_line(files=["f1"], tax="7.50")]
    row = _take(db, lines=lines, files=[])
    _match(db, category)
    _costed(db)
    assert _hand_in(db, row), row.waits
    theirs = _claim_of(db, row)
    _vote(db, org, theirs, FIONA)
    vat = ACCOUNTS[VAT_ACCOUNT.key]
    assert books.balance(vat) == Decimal("15.00")
    # paid there after all, and its receipt is the one paid here
    _take(db, lines=lines, files=[{"id": "f1"}], answered="paid", said_here=True)
    row.files_taken = {"f1": str(_file())}
    db.flush()
    _take_approval_back(db, theirs)
    _record(db, row)
    assert books.balance(COST) == Decimal("92.50")
    assert books.balance(vat) == Decimal("7.50")
    assert books.balance(ADVANCES) == Decimal("100.00")
    assert books.balance(BANK) == Decimal("-200.00")
    assert books.balance(OWED) == 0
