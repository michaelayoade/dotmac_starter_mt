"""A claim another application approved, paid here (E66, D-1364). Not run."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_expenses import claim_port, claim_received
from dotmac_expenses.claim_records import (
    ClaimAnswerShare,
    ClaimCategoryMatch,
    ClaimReceived,
    ClaimReceiving,
    ReceivedState,
)
from dotmac_expenses.contracts import ClaimStatus
from dotmac_expenses.models import (
    ExpenseCategory,
    ExpenseClaim,
    ExpenseClaimLine,
)
from dotmac_kernel.models import Tenant
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
CLAIMANT, APPROVER = uuid.uuid4(), uuid.uuid4()
PEOPLE = {"staff-1": CLAIMANT, "staff-2": APPROVER}
MARK = ["m1", False]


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
        ClaimReceived,
        ClaimCategoryMatch,
        ClaimReceiving,
        ClaimAnswerShare,
    ):
        model.__table__.create(engine)
    session = Session(engine)
    session.add(Tenant(id=TENANT, slug="alpha", name="Alpha"))
    session.flush()
    MARK[:] = ["m1", False]
    monkeypatch.setattr(
        claim_port,
        "_RECEIVER",
        [claim_port.Receiver(lambda d, t: tuple(MARK), lambda *a: None, lambda *a: {})],
    )
    monkeypatch.setattr(claim_received, "party_of", lambda d, t, s: PEOPLE.get(s))
    monkeypatch.setattr(claim_received, "company_currency", lambda d, t: "NGN")
    monkeypatch.setattr(
        claim_received,
        "_left_before",
        stand_in(claim_received._left_before, lambda *a: False),
    )
    yield session
    session.close()
    engine.dispose()


def _line(**said: Any) -> dict[str, Any]:
    return {
        "category": "c1",
        "category_name": "Fuel",
        "words": "Fuel",
        "amount": "100.00",
        "tax": "7.50",
        "day": "2026-12-01",
        "files": [],
        **said,
    }


def _take(db: Session, other: str = "x1", **said: Any) -> ClaimReceived | None:
    record = {
        "number": "EXP-1",
        "claimant": "staff-1",
        "approver": "staff-2",
        "approved_at": "2026-12-01T09:00:00+00:00",
        "purpose": "Site visit",
        "day": "2026-12-01",
        "currency": "NGN",
        "lines": [_line()],
        "files": [],
        **said,
    }
    return claim_received.take(
        db,
        SimpleNamespace(
            tenant_id=TENANT,
            installation_id=uuid.uuid4(),
            payload={"id": other, "source_application": "sub", "record": record},
        ),
    )


def _matched(db: Session) -> None:
    category = ExpenseCategory(
        id=uuid.uuid4(), tenant_id=TENANT, code="FUEL", name="Fuel", is_active=True
    )
    db.add(category)
    for row in db.scalars(select(ClaimCategoryMatch)):
        row.category_id = category.id
    db.flush()


def test_sent_twice_is_one_and_their_category_is_asked_once(db: Session) -> None:
    first = _take(db)
    _take(db)
    _take(db, "x2", lines=[_line(), _line()])
    assert len(db.scalars(select(ClaimReceived)).all()) == 2
    assert len(db.scalars(select(ClaimCategoryMatch)).all()) == 1
    assert "Fuel" in first.waits
    assert db.get(ClaimAnswerShare, first.id).state == "waiting"


def test_the_same_id_from_another_application_is_another_claim(db: Session) -> None:
    row = _take(db)
    assert claim_received.claim_id_of(row) != claim_received.claim_id_of(
        SimpleNamespace(tenant_id=TENANT, application="fin", other_id="x1")
    )


def test_a_claimant_who_is_not_staff_here_waits(db: Session) -> None:
    row = _take(db, claimant="nobody")
    assert row.waits == claim_received.NOT_STAFF


def test_a_receipt_not_yet_here_waits(db: Session) -> None:
    _take(db)
    _matched(db)
    row = _take(db, files=[{"id": "f1"}])
    assert row.waits == claim_received.NO_FILES
    row.files_taken = {"f1": ""}
    assert claim_received.why_waits(db, row) == claim_received.BAD_FILE


@pytest.mark.parametrize("answered", ["paid", "booked"])
def test_answered_before_it_came_is_held_and_silent(db: Session, answered: str) -> None:
    row = _take(db, answered=answered)
    assert row.held
    assert db.get(ClaimAnswerShare, row.id) is None


def test_after_a_restore_what_was_approved_before_is_held(db: Session) -> None:
    _take(db)
    MARK[0] = "m2"
    assert _take(db, "x2").held


def test_ended_there_before_it_was_seen_is_never_made(db: Session) -> None:
    row = _take(db, answered="refused")
    assert row.standing == ReceivedState.REFUSED
    assert db.get(ClaimAnswerShare, row.id).state == "refused"


def test_said_paid_there_while_handed_in_ends_it(db: Session) -> None:
    row = _take(db)
    claim = ExpenseClaim(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        reference="EXP-9",
        claimant_party_id=CLAIMANT,
        purpose="Site visit",
        claim_date=date(2026, 12, 1),
        currency_code="NGN",
        total_claimed_amount=Decimal(100),
        status=ClaimStatus.SUBMITTED,
    )
    db.add(claim)
    row.claim_id, row.standing = claim.id, ReceivedState.HANDED_IN
    db.flush()
    _take(db, answered="paid")
    assert row.ended_there == "paid"
    assert claim_received.why_ended(db, TENANT, claim.id) == ""
    assert claim_received.why_paid_there(db, TENANT, claim.id)
    assert "Claim it again in sub" in claim_received.closed_to_people(
        db, TENANT, claim.id
    )


def test_our_own_paid_answer_coming_back_holds_nothing(db: Session) -> None:
    row = _take(db)
    row.said_paid = True
    _take(db, answered="paid")
    assert not row.held and not row.ended_there


def test_what_a_person_there_said_is_no_echo_of_ours(db: Session) -> None:
    row = _take(db)
    row.said_paid, row.standing = True, ReceivedState.HANDED_IN
    db.flush()
    _take(db, answered="paid", said_here=True)
    assert row.ended_there == "paid"


def test_paid_before_is_not_undone_by_a_refusal(db: Session) -> None:
    row = _take(db, answered="booked")
    row.standing, row.held = ReceivedState.PAID_BEFORE, False
    row.paid_before, row.paid_before_on = Decimal(100), date(2026, 12, 3)
    db.flush()
    _take(db, answered="refused")
    assert row.standing == ReceivedState.PAID_BEFORE
    assert "compare" in row.note


def test_the_approval_there_counts_only_for_another_who_worked_here(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(claim_received, "company_day", lambda *a: date(2026, 12, 1))
    row = _take(db)
    assert claim_received.counted_approver(db, row) == APPROVER
    row.approved_by = CLAIMANT
    assert claim_received.counted_approver(db, row) is None
    row.approved_by = APPROVER
    monkeypatch.setattr(
        claim_received,
        "_left_before",
        stand_in(claim_received._left_before, lambda *a: True),
    )
    assert claim_received.counted_approver(db, row) is None


@pytest.mark.parametrize("other_holder", [True, False])
def test_nobody_releases_their_own_while_somebody_else_can(
    db: Session, monkeypatch: pytest.MonkeyPatch, other_holder: bool
) -> None:
    row = _take(db, answered="booked")
    others = [SimpleNamespace(id=APPROVER)] if other_holder else []
    monkeypatch.setattr(
        claim_received,
        "holders",
        lambda *a: [SimpleNamespace(id=CLAIMANT), *others],
    )
    ctx = SimpleNamespace(
        db=db,
        tenant_id=TENANT,
        now=datetime(2026, 12, 2, tzinfo=UTC),
        actor=SimpleNamespace(id=CLAIMANT),
    )
    if other_holder:
        with refused_saying("own claim"):
            claim_received.take_it(ctx, row.id, {})
        assert row.held
    else:
        claim_received.take_it(ctx, row.id, {})
        assert not row.held
