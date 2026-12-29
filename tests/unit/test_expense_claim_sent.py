"""A claim approved here and paid by another application (D-1364): the side
where it is made. Not run."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_approvals import StepState
from dotmac_expenses import claim_ground, claim_port, claim_sending, liability
from dotmac_expenses.claim_records import ClaimMoney, ClaimSent, ClaimToPayShare
from dotmac_expenses.contracts import ClaimStatus, InvalidLifecycle
from dotmac_expenses.models import (
    ExpenseCategory,
    ExpenseClaim,
    ExpenseClaimLine,
    ExpenseReceipt,
    HistoricalClaimReceipt,
)
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.models import Tenant
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
CLAIMANT, APPROVER = uuid.uuid4(), uuid.uuid4()
AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
IDS = {CLAIMANT: "staff-1", APPROVER: "staff-2"}


@pytest.fixture()
def db(monkeypatch: pytest.MonkeyPatch) -> Any:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_expenses": None}},
    )
    for model in (
        Tenant,
        ExpenseCategory,
        ExpenseClaim,
        ExpenseClaimLine,
        ExpenseReceipt,
        ClaimMoney,
        ClaimSent,
        ClaimToPayShare,
    ):
        model.__table__.create(engine)
    session = Session(engine)
    session.add(Tenant(id=TENANT, slug="alpha", name="Alpha"))
    session.add(ClaimMoney(id=uuid.uuid4(), tenant_id=TENANT, application="fin"))
    session.flush()
    monkeypatch.setattr(
        claim_port,
        "_PAYER",
        [claim_port.Payer(lambda *a: {"fin"}, lambda d, t, app, p: IDS.get(p))],
    )
    yield session
    session.close()
    engine.dispose()


def _claim(db: Session) -> ExpenseClaim:
    claim = ExpenseClaim(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        reference="EXP-1",
        claimant_party_id=CLAIMANT,
        purpose="Site visit",
        claim_date=date(2026, 12, 1),
        currency_code="NGN",
        total_claimed_amount=Decimal(200),
        total_approved_amount=Decimal(100),
        status=ClaimStatus.APPROVED,
        decided_at=AT,
    )
    line = ExpenseClaimLine(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        claim_id=claim.id,
        category_id=uuid.uuid4(),
        sequence=0,
        description="Fuel",
        claimed_amount=Decimal(200),
        approved_amount=Decimal(100),
        tax_amount=Decimal(15),
        expense_date=date(2026, 12, 1),
        lowered_reason="Half was private",
    )
    db.add_all((claim, line))
    db.flush()
    db.refresh(claim)
    return claim


def _run(voter: uuid.UUID | None) -> Any:
    steps = (
        []
        if voter is None
        else [SimpleNamespace(state=StepState.DONE, completed_by=voter)]
    )
    return SimpleNamespace(steps=steps)


def _answer(db: Session, claim_id: uuid.UUID, state: str, **said: Any) -> None:
    claim_sending.take_answer(
        db,
        SimpleNamespace(
            tenant_id=TENANT,
            payload={
                "source_application": "fin",
                "record": {"claim": str(claim_id), "state": state, **said},
            },
        ),
    )


def test_approved_goes_by_their_ids_and_the_approved_amounts(db: Session) -> None:
    claim = _claim(db)
    claim_sending.approved(db, TENANT, claim, _run(APPROVER))
    share = db.get(ClaimToPayShare, claim.id)
    assert (share.claimant, share.approver) == ("staff-1", "staff-2")
    assert share.lines[0]["amount"].startswith("100")
    assert share.lines[0]["tax"] == "7.50"


@pytest.mark.parametrize("voter", [None, uuid.uuid4()])
def test_nobody_linked_or_nobody_approving_refuses(
    db: Session, voter: uuid.UUID | None
) -> None:
    with pytest.raises(InvalidLifecycle):
        claim_sending.approved(db, TENANT, _claim(db), _run(voter))


def test_it_is_closed_here_until_finance_refuses(db: Session) -> None:
    claim = _claim(db)
    claim_sending.approved(db, TENANT, claim, _run(APPROVER))
    assert "ask them to refuse" in claim_sending.why_closed_here(db, TENANT, claim.id)
    _answer(db, claim.id, "refused", why="Twice")
    assert claim_sending.why_closed_here(db, TENANT, claim.id) == ""
    assert claim_sending._refused(db, TENANT) == [claim.id]
    _answer(db, claim.id, "refused", why="Twice")  # sent twice
    assert len(db.scalars(select(ClaimSent)).all()) == 1


def test_a_claim_only_finance_has_is_listed(db: Session) -> None:
    other = uuid.uuid4()
    _answer(db, other, "paid", currency="NGN", paid="10")
    row = db.get(ClaimSent, other)
    assert row.only_there and row.answer == "paid"


def _ctx(db: Session, person: uuid.UUID = APPROVER) -> Any:
    return SimpleNamespace(
        db=db, tenant_id=TENANT, now=AT, actor=SimpleNamespace(id=person)
    )


GONE = {"compared": "true", "what_became": "Closed"}


def test_it_comes_back_at_once_and_what_was_sent_stays_theirs(db: Session) -> None:
    claim = _claim(db)
    claim_sending.approved(db, TENANT, claim, _run(APPROVER))
    switch = claim_sending.switch(db, TENANT)
    claim_sending.bring_back(_ctx(db), switch.id, {})
    assert claim_sending.paid_by(db, TENANT) == ""
    assert "ask them to refuse" in claim_sending.why_closed_here(db, TENANT, claim.id)


def test_nothing_is_said_for_an_application_that_still_answers(db: Session) -> None:
    claim = _claim(db)
    claim_sending.approved(db, TENANT, claim, _run(APPROVER))
    with refused_saying("still answers"):
        claim_sending.not_paid_there(_ctx(db), claim.id, GONE)


def test_gone_and_paid_in_part_or_not_at_all(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    claim = _claim(db)
    claim_sending.approved(db, TENANT, claim, _run(APPROVER))
    monkeypatch.setattr(
        claim_port,
        "_PAYER",
        [claim_port.Payer(lambda *a: set(), lambda d, t, app, p: IDS.get(p))],
    )
    with refused_saying("tick"):
        claim_sending.not_paid_there(_ctx(db), claim.id, {"what_became": "Closed"})
    said = {**GONE, "paid_day": "2026-12-20", "paid_amount": "40"}
    claim_sending.paid_there(_ctx(db), claim.id, said)
    row = db.get(ClaimSent, claim.id)
    assert (row.answer, row.open_amount) == ("paid", Decimal(60))
    assert "claim that part again" in row.why


def test_refused_is_final_here(db: Session) -> None:
    claim = _claim(db)
    claim_sending.approved(db, TENANT, claim, _run(APPROVER))
    _answer(db, claim.id, "refused", why="Twice")
    _answer(db, claim.id, "paid", paid="100")
    row = db.get(ClaimSent, claim.id)
    assert row.answer == "refused" and "compare" in row.why
    assert db.get(ClaimToPayShare, claim.id).answered == "refused"


def test_no_receipt_leaves_once_the_approval_is_taken_back(db: Session) -> None:
    claim = _claim(db)
    db.add(
        ExpenseReceipt(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            claim_line_id=claim.lines[0].id,
            file_id=uuid.uuid4(),
            original_filename="fuel.pdf",
            media_type="application/pdf",
            size_bytes=3,
            sha256="0" * 64,
        )
    )
    db.flush()
    assert len(claim_sending._receipts(db, TENANT, claim.id)) == 1
    claim.status = ClaimStatus.APPROVAL_WITHDRAWN
    db.flush()
    assert claim_sending._receipts(db, TENANT, claim.id) == []


def test_only_the_job_that_does_it_stands_on_the_ground() -> None:
    claim_id = uuid.uuid4()
    said: dict[str, Any] = {
        "tenant_id": TENANT,
        "run_id": claim_id,
        "command": "expenses.step_claim_approval_withdrawn",
        "subject_id": str(claim_id),
        "content_digest": claim_ground.said(claim_id),
        "refused": "",
        "acted_by": None,
        "act_key": "k",
    }
    with pytest.raises(ForbiddenError):
        claim_ground._covers(None, **said)
    with claim_ground.acting_for(claim_id):
        claim_ground._covers(None, **said)
        with pytest.raises(ForbiddenError):
            claim_ground._covers(None, **{**said, "subject_id": str(uuid.uuid4())})


def _gone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        claim_port,
        "_PAYER",
        [claim_port.Payer(lambda *a: set(), lambda d, t, app, p: IDS.get(p))],
    )


@pytest.mark.parametrize("press", ["paid", "not paid"])
def test_what_a_person_said_is_never_overwritten(
    db: Session, monkeypatch: pytest.MonkeyPatch, press: str
) -> None:
    claim = _claim(db)
    claim_sending.approved(db, TENANT, claim, _run(APPROVER))
    _gone(monkeypatch)
    if press == "paid":
        said = {**GONE, "paid_day": "2026-11-30", "paid_amount": "100"}
        claim_sending.paid_there(_ctx(db), claim.id, said)
    else:
        claim_sending.not_paid_there(_ctx(db), claim.id, GONE)
    before = db.get(ClaimSent, claim.id).answer
    _answer(db, claim.id, "booked", paid="0")
    row = db.get(ClaimSent, claim.id)
    assert row.answer == before and "compare" in row.why
    assert db.get(ClaimToPayShare, claim.id).answered == before


@pytest.mark.parametrize(
    ("amount", "day", "words"),
    [("30", "2026-11-30", "was paid"), ("40", "2026-12-02", "still to come")],
)
def test_paid_there_takes_no_less_than_said_and_no_day_to_come(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    amount: str,
    day: str,
    words: str,
) -> None:
    claim = _claim(db)
    claim_sending.approved(db, TENANT, claim, _run(APPROVER))
    _answer(db, claim.id, "part_paid", owed="100", paid="40", currency="NGN")
    _gone(monkeypatch)
    said = {**GONE, "paid_day": day, "paid_amount": amount}
    with refused_saying(words):
        claim_sending.paid_there(_ctx(db), claim.id, said)
    with refused_saying("how much"):
        claim_sending.not_paid_there(_ctx(db), claim.id, GONE)


def test_the_opening_balance_road_makes_no_debt_for_a_sent_claim(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    claim = _claim(db)
    claim_sending.approved(db, TENANT, claim, _run(APPROVER))
    monkeypatch.setattr(liability, "_validate_historical_command", lambda c: None)
    monkeypatch.setattr(
        liability,
        "_run_verifier",
        stand_in(liability._run_verifier, _no_evidence_needed),
    )
    monkeypatch.setattr(liability, "HistoricalClaimLiabilityEvidence", SimpleNamespace)
    monkeypatch.setattr(
        liability,
        "_check_historical_evidence",
        stand_in(liability._check_historical_evidence, lambda *a, **k: "f"),
    )
    monkeypatch.setattr(
        liability, "_once", stand_in(liability._once, lambda s, **k: k["operation"](s))
    )
    HistoricalClaimReceipt.__table__.create(db.get_bind())
    command = SimpleNamespace(
        claim_id=claim.id, evidence_reference="e", admitted_by="x"
    )
    with pytest.raises(InvalidLifecycle, match="another application"):
        liability.admit_historical_claim_liability(
            db,
            scope=SimpleNamespace(tenant_id=TENANT),
            command=command,
            verifier=SimpleNamespace(verify=lambda *a: None),
            idempotency_key="k",
            idempotency_expires_at=None,
            admitted_at=AT,
        )


def _no_evidence_needed(*args: Any, **kwargs: Any) -> Any:
    return None, SimpleNamespace()
