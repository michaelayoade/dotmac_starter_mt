"""What must hold for claims and advances: each category to its account, booked
once, somebody else approves, an advance ends at zero, money is paid once, and
cancelling reverses."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from dotmac_expenses import booking_claims, money
from dotmac_expenses.advance_approval import ADVANCE_PROCESS
from dotmac_expenses.approval import CLAIM_PROCESS
from dotmac_expenses.contracts import (
    ClaimStatus,
    Conflict,
    InvalidCommand,
    InvalidLifecycle,
)
from dotmac_expenses.models import (
    TENANT_TABLES,
    CashAdvance,
    ExpenseCategory,
    ExpenseClaim,
    ExpenseClaimLine,
    metadata_table,
)
from dotmac_expenses.money_settings import (
    ADVANCE_ACCOUNT,
    OWED_ACCOUNT,
    VAT_ACCOUNT,
)
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.booking import Entry, bind_ledger
from dotmac_kernel.idempotency_models import IdempotencyRecord
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.models import Party, PartyPerson, PartyType, Tenant
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from tests.expense_flow import (
    arranged,
    install_expense_commands,
    sign_in,
    without_row_locks,
)

TENANT, ME, OTHER = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
NOW = datetime(2026, 3, 10, 9, 0, tzinfo=UTC)
DAY = date(2026, 3, 11)
ACCOUNTS = {
    spec.key: uuid.uuid4() for spec in (OWED_ACCOUNT, ADVANCE_ACCOUNT, VAT_ACCOUNT)
}
#: What the VAT setting says in the test that runs.
VAT = {"mode": "none"}
BANK, FUEL, HOTEL = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


class _Books:
    """A ledger that keeps what stands, once per document."""

    def __init__(self) -> None:
        self.standing: dict[tuple[str, uuid.UUID], Entry] = {}

    def book(self, db, *, tenant_id, owner, kind, document_id, entry, actor_id):
        assert self.standing.setdefault((kind, document_id), entry) == entry
        return f"{kind}:{document_id}"

    def reverse(self, db, *, tenant_id, owner, kind, document_id, **_):
        return "reversed" if self.standing.pop((kind, document_id), None) else None

    def balance(self, account: uuid.UUID) -> Decimal:
        return sum(
            (
                (line.debit - line.credit) * (entry.rate or 1)
                for entry in self.standing.values()
                for line in entry.lines
                if line.account_id == account
            ),
            Decimal(0),
        )


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    install_expense_commands(monkeypatch)
    without_row_locks(monkeypatch)
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_expenses": None}},
    )

    # Savepoints as PostgreSQL has them.
    @event.listens_for(engine, "connect")
    def _no_implicit_begin(connection, _):
        connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _begin(connection):
        connection.exec_driver_sql("BEGIN")

    for model in (Tenant, Party, PartyPerson, IdempotencyRecord, AuditEvent):
        model.__table__.create(engine)
    for name in TENANT_TABLES:
        metadata_table(name).create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="alpha", name="Alpha"))
        for person, name in ((ME, "Claimant"), (OTHER, "Finance")):
            session.add(
                Party(
                    id=person,
                    tenant_id=TENANT,
                    party_type=PartyType.person,
                    display_name=name,
                )
            )
        session.flush()
        sign_in(session, TENANT, OTHER)
        yield session
    engine.dispose()


@pytest.fixture
def books(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Books]:
    ledger = _Books()
    bind_ledger(ledger)
    # Sign-in and roles are the kernel's; these tests are about the money.
    monkeypatch.setattr(money, "_person", lambda ctx: uuid.UUID(ctx.actor_id))
    monkeypatch.setattr(money, "_allowed", lambda ctx, _: uuid.UUID(ctx.actor_id))
    for module in (money, booking_claims):
        monkeypatch.setattr(module, "account_of", lambda db, t, s: ACCOUNTS[s.key])
    monkeypatch.setattr(
        money, "_next_number", stand_in(money._next_number, lambda *a, **k: "ADV-1")
    )
    # The ledger's list of accounts: BANK is the one that counts as cash.
    monkeypatch.setattr(
        money,
        "listed_accounts",
        stand_in(money.listed_accounts, lambda *a, **k: [(str(BANK), "Bank")]),
    )
    monkeypatch.setitem(VAT, "mode", "none")
    monkeypatch.setattr(booking_claims, "resolve", lambda *a, **k: VAT["mode"])
    yield ledger
    bind_ledger(None)


def _as(db: Session, person: uuid.UUID) -> ListContext:
    return ListContext(db, TENANT, None, str(person), NOW, audience=STAFF)


def _claim(db: Session, *lines: tuple[uuid.UUID, str]) -> ExpenseClaim:
    """An approved claim of ME, one category per line."""
    total = sum((Decimal(amount) for _, amount in lines), Decimal(0))
    claim = ExpenseClaim(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        reference=f"C-{uuid.uuid4().hex[:6]}",
        claimant_party_id=ME,
        purpose="Trip",
        claim_date=date(2026, 3, 1),
        currency_code="NGN",
        total_claimed_amount=total,
        total_approved_amount=total,
        status=ClaimStatus.APPROVED,
        evaluation_batch_id=uuid.uuid4(),
    )
    with arranged(db, ExpenseClaim):  # approved already
        db.add(claim)
    for number, (account, amount) in enumerate(lines):
        category = ExpenseCategory(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            code=uuid.uuid4().hex[:8],
            name="Category",
            expense_account_id=account,
        )
        db.add(category)
        db.add(
            ExpenseClaimLine(
                tenant_id=TENANT,
                claim_id=claim.id,
                category_id=category.id,
                sequence=number,
                description="Line",
                claimed_amount=Decimal(amount),
                approved_amount=Decimal(amount),
                expense_date=date(2026, 3, 1),
            )
        )
    db.flush()
    return claim


def _advance(db: Session, amount: str):
    me, other = _as(db, ME), _as(db, OTHER)
    advance = money.request_advance(
        me,
        person_party_id=ME,
        purpose="Trip",
        amount=Decimal(amount),
        currency_code="NGN",
    )
    # The approval itself is the approvals module's; this is its result.
    with arranged(db, CashAdvance):
        advance.status, advance.approved_amount = "approved", advance.amount
    return money.pay_advance_by_hand(
        other, advance.id, from_account_id=BANK, day=DAY, reference="T-1"
    )


def test_somebody_else_approves_claims_and_advances_by_default() -> None:
    for process in (CLAIM_PROCESS, ADVANCE_PROCESS):
        assert process.default_settings.allow_own_approval is False
        assert process.default_settings.allow_repeat_approver is False
    assert "person" in ADVANCE_PROCESS.own_people


def test_each_category_goes_to_its_account_once(db: Session, books: _Books) -> None:
    claim = _claim(db, (FUEL, "30.00"), (HOTEL, "70.00"))
    money.book_claim(_as(db, OTHER), claim.id)
    with pytest.raises(Conflict):
        money.book_claim(_as(db, ME), claim.id)
    assert books.balance(FUEL) == Decimal("30.00")
    assert books.balance(HOTEL) == Decimal("70.00")
    assert books.balance(ACCOUNTS[OWED_ACCOUNT.key]) == Decimal("-100.00")


def test_a_larger_claim_uses_the_advance_and_the_rest_is_paid(
    db: Session, books: _Books
) -> None:
    claim = _claim(db, (FUEL, "100.00"))
    money.book_claim(_as(db, OTHER), claim.id)
    advance = _advance(db, "60.00")
    money.use_advance(_as(db, ME), advance.id, claim.id)
    assert advance.status == "settled"
    with pytest.raises((Conflict, InvalidLifecycle, ValueError)):
        money.use_advance(_as(db, ME), advance.id, claim.id)
    money.pay_claim_by_hand(
        _as(db, OTHER), claim.id, from_account_id=BANK, day=DAY, reference="T-2"
    )
    assert books.balance(ACCOUNTS[OWED_ACCOUNT.key]) == 0
    assert books.balance(ACCOUNTS[ADVANCE_ACCOUNT.key]) == 0
    assert books.balance(BANK) == Decimal("-100.00")
    with pytest.raises(InvalidLifecycle):
        money.pay_claim_by_hand(
            _as(db, OTHER), claim.id, from_account_id=BANK, day=DAY, reference="T-3"
        )


def test_the_rest_of_an_advance_comes_back_to_zero(db: Session, books: _Books) -> None:
    claim = _claim(db, (FUEL, "40.00"))
    money.book_claim(_as(db, OTHER), claim.id)
    advance = _advance(db, "100.00")
    money.use_advance(_as(db, ME), advance.id, claim.id)
    assert money.advance_left(db, TENANT, advance) == Decimal("60.00")
    money.repay_advance(
        _as(db, OTHER),
        advance.id,
        amount=Decimal("60.00"),
        into_account_id=BANK,
        day=DAY,
        reference="R-1",
    )
    assert advance.status == "settled"
    assert books.balance(ACCOUNTS[ADVANCE_ACCOUNT.key]) == 0


def test_a_repayment_is_taken_back(db: Session, books: _Books) -> None:
    advance = _advance(db, "100.00")
    paid = money.repay_advance(
        _as(db, OTHER),
        advance.id,
        amount=Decimal("100.00"),
        into_account_id=BANK,
        day=DAY,
        reference="R-2",
    )
    money.undo_advance_use(_as(db, OTHER), paid.id, reason="returned", day=DAY)

    assert advance.status == "paid_out"
    assert money.advance_left(db, TENANT, advance) == Decimal("100.00")
    assert books.balance(ACCOUNTS[ADVANCE_ACCOUNT.key]) == Decimal("100.00")


def test_a_payment_in_a_bank_file_is_not_made_again_by_hand(
    db: Session, books: _Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _InAFile:
        def claim(self, ctx, kind, source_id, reference):
            raise Conflict("already in a bank file")

    claim = _claim(db, (FUEL, "10.00"))
    money.book_claim(_as(db, OTHER), claim.id)
    monkeypatch.setattr(money, "_paid_once", _InAFile())
    with pytest.raises(Conflict):
        money.pay_claim_by_hand(
            _as(db, OTHER), claim.id, from_account_id=BANK, day=DAY, reference="T-4"
        )
    assert books.balance(BANK) == 0


@pytest.mark.parametrize("with_advance", [False, True])
def test_cancelling_reverses_and_frees_the_advance(
    db: Session, books: _Books, monkeypatch: pytest.MonkeyPatch, with_advance: bool
) -> None:
    monkeypatch.setattr(money, "_paid_once", None)
    claim = _claim(db, (FUEL, "30.00"), (HOTEL, "20.00"))
    money.book_claim(_as(db, OTHER), claim.id)
    advance = _advance(db, "50.00") if with_advance else None
    if advance is not None:
        money.use_advance(_as(db, ME), advance.id, claim.id)
    money.cancel_approved_claim(_as(db, OTHER), claim.id, reason="Wrong", day=DAY)
    for account in (FUEL, HOTEL, ACCOUNTS[OWED_ACCOUNT.key]):
        assert books.balance(account) == 0
    if advance is not None:
        assert money.advance_left(db, TENANT, advance) == Decimal("50.00")


@pytest.mark.parametrize("mode", ["none", "immediate"])
def test_vat_is_booked_apart_only_when_switched_on(
    db: Session, books: _Books, mode: str
) -> None:
    VAT["mode"] = mode
    claim = _claim(db, (FUEL, "107.50"))
    claim.lines[0].tax_amount = Decimal("7.50")
    db.flush()
    money.book_claim(_as(db, OTHER), claim.id)
    apart = Decimal("7.50") if mode == "immediate" else Decimal(0)
    assert books.balance(ACCOUNTS[VAT_ACCOUNT.key]) == apart
    assert books.balance(FUEL) == Decimal("107.50") - apart
    assert books.balance(ACCOUNTS[OWED_ACCOUNT.key]) == Decimal("-107.50")


@pytest.mark.parametrize("named", [True, False])
def test_the_bank_books_to_the_account_the_file_paid_from(
    db: Session, books: _Books, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    from dotmac_banking.paying import PaidByBankV1
    from dotmac_kernel.commands import Key

    monkeypatch.setattr(money, "_paid_once", money._paid_once)  # restored after
    from dotmac_expenses import bank_pay

    claim = _claim(db, (FUEL, "10.00"))
    money.book_claim(_as(db, OTHER), claim.id)
    done = PaidByBankV1(
        source_id=money.liability_of(db, TENANT, claim.id).id,
        day=DAY,
        reference="B-1",
        bank_account_id=uuid.uuid4(),
        cash_account_ref=str(BANK) if named else None,
        key=Key("form", "paid-1"),
    )
    if not named:
        with pytest.raises(InvalidLifecycle):
            bank_pay._claim_paid(_as(db, OTHER), done)
        assert books.balance(BANK) == 0
        return
    bank_pay._claim_paid(_as(db, OTHER), done)
    assert books.balance(BANK) == Decimal("-10.00")
    assert books.balance(ACCOUNTS[OWED_ACCOUNT.key]) == 0


def test_only_a_cash_or_bank_account_pays_or_takes_back(
    db: Session, books: _Books
) -> None:
    other = _as(db, OTHER)
    claim = _claim(db, (FUEL, "100.00"))
    with pytest.raises(InvalidCommand, match="cash or bank"):
        money.pay_claim_by_hand(
            other, claim.id, from_account_id=FUEL, day=DAY, reference="T-2"
        )
    advance = _advance(db, "50.00")
    with pytest.raises(InvalidCommand, match="cash or bank"):
        money.repay_advance(
            other,
            advance.id,
            amount=Decimal("10.00"),
            into_account_id=FUEL,
            day=DAY,
            reference="T-3",
        )
