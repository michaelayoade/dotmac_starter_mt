"""D-580: what leaves the bank is noted once, and a payment taken back is
settled once. Written new, not run.

Stand-ins: the task queue (`enqueue_task` keeps what was asked), `_noting`
(the outbox registry), and in the task cases banking's two commands.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import dotmac_durable_timers
import pytest
from dotmac_banking import bankfile, commands, paid_out, told
from dotmac_banking.contracts import StatementLineDirection
from dotmac_banking.matching import Candidate, clear_suggestion
from dotmac_banking.models import (
    TENANT_MODELS,
    BankAccount,
    PaymentClaim,
)
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

_KIND = "payables.supplier_payment"
_LEDGER = "made-up-ledger"
_DAY = date(2026, 1, 5)


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_banking": None}},
    )
    Base.metadata.create_all(
        engine,
        tables=[Tenant.__table__, *(model.__table__ for model in TENANT_MODELS)],
    )
    with Session(engine) as session:
        yield session
    engine.dispose()


@pytest.fixture
def asked(monkeypatch) -> list:
    found: list = []
    monkeypatch.setattr(paid_out, "_noting", lambda: True)
    monkeypatch.setattr(
        dotmac_durable_timers,
        "enqueue_task",
        lambda db, **how: found.append(how),
    )
    return found


def _ctx(db) -> ListContext:
    tenant = Tenant(slug=f"t-{uuid4().hex[:8]}", name="T")
    db.add(tenant)
    db.flush()
    return ListContext(
        db=db,
        tenant_id=tenant.id,
        actor=None,
        actor_id=str(uuid4()),
        now=datetime(2026, 1, 5, tzinfo=UTC),
        permissions=frozenset(),
        audience=STAFF,
    )


def _account(ctx, name: str, **said) -> BankAccount:
    row = BankAccount(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        institution_id=uuid4(),
        account_code=name,
        account_name=name,
        account_type_code="current",
        minor_units=2,
        status="active",
        **{
            "currency_code": "NGN",
            "holds": "our_money",
            "cash_account_ref": _LEDGER,
            **said,
        },
    )
    ctx.db.add(row)
    ctx.db.flush()
    return row


def _pay(ctx, source_id, **said) -> None:
    bankfile.claim_by_hand(ctx, _KIND, source_id, "cash")
    paid_out.note_paid_out(
        ctx,
        _KIND,
        source_id,
        day=_DAY,
        amount=Money.of(Decimal("95"), currency("NGN")),
        reference="r",
        words="Supplier payment",
        **{"ledger_account": _LEDGER, **said},
    )


def test_paid_again_after_taking_back_is_noted_again(db, asked) -> None:
    ctx, source_id = _ctx(db), uuid4()
    _account(ctx, "one")
    _pay(ctx, source_id)
    bankfile.release_by_hand(ctx, _KIND, source_id, "mistake", day=_DAY)
    _pay(ctx, source_id)
    outs = [a for a in asked if a["task"] == told.OUT_TASK]
    assert len(outs) == 2
    assert outs[0]["args"].ref != outs[1]["args"].ref
    assert outs[0]["dedupe_key"] != outs[1]["dedupe_key"]
    assert [a["args"].amount for a in outs] == [Decimal("95")] * 2


def test_two_accounts_on_one_ledger_account_are_asked_about(db, asked) -> None:
    ctx = _ctx(db)
    _account(ctx, "one")
    two = _account(ctx, "two")
    with pytest.raises(ConflictError):
        _pay(ctx, uuid4())
    _pay(ctx, uuid4(), bank_account=str(two.id))
    assert [a["args"].account_id for a in asked] == [two.id]


def test_the_bank_account_itself_is_named_without_a_ledger_account(db, asked) -> None:
    """Without the books no ledger account leads to a bank account."""
    ctx = _ctx(db)
    one = _account(ctx, "one", cash_account_ref=None)
    _account(ctx, "two", cash_account_ref=None)
    _pay(ctx, uuid4(), ledger_account="", bank_account_id=one.id)
    assert [a["args"].account_id for a in asked] == [one.id]


def test_an_account_that_is_not_ours_to_pay_from_is_refused(db, asked) -> None:
    ctx, other = _ctx(db), _ctx(db)
    for row in (
        _account(ctx, "dollars", currency_code="USD"),
        _account(ctx, "card", holds="owed_on_a_card"),
        _account(other, "theirs"),
    ):
        with pytest.raises(ConflictError, match="not a bank account of ours"):
            _pay(ctx, uuid4(), bank_account_id=row.id)
    assert asked == []


def test_without_a_bank_account_nothing_is_noted(db, asked) -> None:
    ctx = _ctx(db)
    _pay(ctx, uuid4())
    assert asked == []
    assert db.scalars(select(PaymentClaim.note_ref)).one() is None


@pytest.mark.parametrize(
    ("left", "held", "near", "withdrawn"),
    [
        (False, None, True, True),
        (True, None, False, False),
        (None, None, False, True),
        (None, None, True, False),
        (False, "matched", False, False),
    ],
)
def test_what_becomes_of_the_note(monkeypatch, left, held, near, withdrawn) -> None:
    did: list = []
    note = SimpleNamespace(
        id=uuid4(),
        status="standing",
        account_id=uuid4(),
        effective_on=_DAY,
        amount=Decimal("95"),
        currency_code="NGN",
        minor_units=2,
        description="Supplier payment",
        reference="r",
        direction=StatementLineDirection.DEBIT,
    )
    monkeypatch.setattr(told, "_ctx", lambda db, c: SimpleNamespace(tenant_id=1))
    monkeypatch.setattr(
        told, "noted", lambda db, t, ref: None if ref.endswith(":back") else note
    )
    monkeypatch.setattr(
        paid_out, "note_held", stand_in(paid_out.note_held, lambda *a, **k: held)
    )
    monkeypatch.setattr(
        paid_out, "line_near", stand_in(paid_out.line_near, lambda *a: near)
    )
    monkeypatch.setattr(
        commands,
        "withdraw_cash_observation",
        stand_in(commands.withdraw_cash_observation, lambda *a, **k: did.append("out")),
    )
    monkeypatch.setattr(
        commands,
        "record_cash_observation",
        stand_in(commands.record_cash_observation, lambda ctx, v, **k: did.append(v)),
    )
    args = told.MoneyTakenBack(ref="paid_out:x", day=_DAY, reason="r", left=left)
    told.note_money_taken_back(None, args, None)
    if withdrawn:
        assert did == ["out"]
    else:
        assert [v.direction.value for v in did] == ["credit"]


def test_a_note_still_waiting_is_waited_for(monkeypatch) -> None:
    monkeypatch.setattr(told, "_ctx", lambda db, c: SimpleNamespace(tenant_id=1))
    monkeypatch.setattr(told, "noted", stand_in(told.noted, lambda *a: None))
    args = told.MoneyTakenBack(ref="x", day=_DAY, reason="r", left=False)
    with pytest.raises(told.NotNotedYet):
        told.note_money_taken_back(None, args, None)


def _candidate(amount: str, batch: str = "", private: str = "") -> Candidate:
    return Candidate(
        uuid4(), _DAY, Decimal(amount), False, False, 0, private=private, batch=batch
    )


def test_one_bank_line_is_suggested_the_whole_file() -> None:
    line = SimpleNamespace(amount=Decimal("300"))
    file = [_candidate("100", "bank.file:1"), _candidate("200", "bank.file:1")]
    other = _candidate("50")
    assert clear_suggestion(line, [*file, other]) == file
    # two files of the same total are no clear answer
    twin = [_candidate("150", "bank.file:2"), _candidate("150", "bank.file:2")]
    assert clear_suggestion(line, [*file, *twin]) == []


def test_the_note_of_money_back_is_dated_the_day_given(db, asked) -> None:
    ctx, source_id = _ctx(db), uuid4()
    _account(ctx, "one")
    _pay(ctx, source_id)
    bankfile.release_by_hand(ctx, _KIND, source_id, "returned", day=date(2025, 12, 3))
    (back,) = [a["args"] for a in asked if a["task"] == told.TAKEN_BACK_TASK]
    assert back.day == date(2025, 12, 3)


def test_money_received_by_hand_is_noted_coming_in(db, asked) -> None:
    ctx, source_id = _ctx(db), uuid4()
    account = _account(ctx, "one")
    paid_out.note_received(
        ctx,
        "payables.supplier_refund",
        source_id,
        day=_DAY,
        amount=Money.of(Decimal("40"), currency("NGN")),
        bank_account_id=account.id,
        reference="r",
        words="Refund from a supplier",
    )
    (note,) = [a["args"] for a in asked]
    assert (note.incoming, note.amount) == (True, Decimal("40"))
