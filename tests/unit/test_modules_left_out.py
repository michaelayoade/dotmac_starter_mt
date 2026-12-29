"""Released without a module the database keeps: never read as nothing open
(D-1970). Not run.

SQLite, with the module table only; which modules the process has is stood in.
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import contributions, module_choice
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.modules import ModuleRegistryError, OpenWork
from dotmac_kernel.removal import ModuleState
from dotmac_payments.manifest import module as payments
from dotmac_payroll import pay, payment_list, settlement_books
from dotmac_payroll import references as payroll_references
from dotmac_payroll.pay import Refused
from dotmac_tax import references as tax_references
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session


@pytest.fixture
def without(monkeypatch: pytest.MonkeyPatch) -> None:
    """A process that has neither Payments nor Banking."""
    monkeypatch.setattr(contributions, "lacks_module", lambda code: True)
    for references in (payroll_references, tax_references):
        monkeypatch.setattr(references, "asked", lambda: None)
        monkeypatch.setattr(references, "is_absent", lambda code: False)
    monkeypatch.setattr(pay, "is_absent", lambda code: False)
    monkeypatch.setattr(pay, "_guard", lambda: None)


def _db(state: str | None, *, table: bool = True) -> Session:
    engine = create_engine("sqlite://")
    if table:
        ModuleState.__table__.create(engine)
    db = Session(engine)
    if state is not None:
        for code in ("payments", "banking"):
            db.add(ModuleState(module=code, schema_name=f"mod_{code}", state=state))
        db.flush()
    return db


@pytest.mark.parametrize("state", ["on", "closing"])
def test_left_out_and_not_taken_off_nothing_is_paid_by_hand(
    without: None, state: str
) -> None:
    db = _db(state)
    with pytest.raises(Refused, match="Payments can't be read"):
        payroll_references.open_reference(db, uuid4(), "2100", "PFA", "NGN")
    with pytest.raises(ConflictError, match="Payments can't be read"):
        tax_references.waiting_references(db, uuid4(), [uuid4()])
    with pytest.raises(Refused, match="Banking can't be read"):
        pay.claim_loan_by_hand(SimpleNamespace(db=db, tenant_id=None), uuid4(), "r")


@pytest.mark.parametrize(
    ("state", "table"), [(None, True), (None, False), ("off", True)]
)
def test_never_here_or_taken_off_it_is_nothing_open(
    without: None, state: str | None, table: bool
) -> None:
    db = _db(state, table=table)
    assert not module_choice.left_out_holding(db, "payments")
    assert payroll_references.open_reference(db, uuid4(), "2100", "P", "NGN") is None
    assert tax_references.waiting_references(db, uuid4(), [uuid4()]) == []


def test_a_process_that_has_the_module_is_not_left_without_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(contributions, "lacks_module", lambda code: False)
    assert not module_choice.left_out_holding(_db("on"), "payments")


def test_payments_stays_on_while_a_number_waits_and_names_it() -> None:
    (work,) = (w for w in payments.still_open if w.table == "payment_references")
    assert work.keeps_on and work.named_by == "coalesce(number, order_id)"
    with pytest.raises(ModuleRegistryError):
        OpenWork("t", "state = 'open'", "open", named_by="a; b")


@pytest.mark.parametrize(
    ("state", "table", "held"),
    [(None, True, True), (None, False, True), ("off", True, False)],
)
def test_without_a_row_the_schema_says_it(
    without: None, state: str | None, table: bool, held: bool
) -> None:
    db = _db(state, table=table)
    for code in ("payments", "banking"):
        db.execute(text(f"ATTACH DATABASE ':memory:' AS mod_{code}"))
    assert module_choice.left_out_holding(db, "payments") is held
    assert module_choice.left_out_holding(db, "banking") is held


def test_banking_left_out_is_said_so(
    without: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _db("on")
    ctx = SimpleNamespace(db=db, tenant_id=None, actor_id=str(uuid4()))
    ctx.can = lambda right: True
    with pytest.raises(ConflictError, match="Banking can't be read"):
        payment_list.run_file(ctx, uuid4(), {})
    day = date(2026, 12, 28)
    payment = SimpleNamespace(
        id=uuid4(), kind=settlement_books.SALARIES, status="paid", paid_on=day
    )
    monkeypatch.setattr(settlement_books, "_payment", lambda *a: payment)
    monkeypatch.setattr(settlement_books, "_not_ahead", lambda *a: None)
    monkeypatch.setattr(settlement_books, "_standing", lambda *a: [])
    monkeypatch.setattr(settlement_books, "_settled_by", lambda *a: [])
    value = SimpleNamespace(record_id=payment.id, day=day, why="wrong")
    with pytest.raises(Refused, match="Banking can't be read"):
        settlement_books._take_back_salaries(ctx, None, value)


def test_payments_here_and_nobody_to_ask_nothing_is_paid_by_hand(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for references in (payroll_references, tax_references):
        monkeypatch.setattr(references, "asked", lambda: None)
        monkeypatch.setattr(references, "is_absent", lambda code: False)
        monkeypatch.setattr(
            references,
            "loaded_modules",
            lambda: SimpleNamespace(codes=frozenset({"payments"})),
        )
    db = _db(None)
    with pytest.raises(Refused, match="can't be asked"):
        payroll_references.open_reference(db, uuid4(), "2100", "PFA", "NGN")
    with pytest.raises(ConflictError, match="can't be asked"):
        tax_references.waiting_references(db, uuid4(), [uuid4()])
