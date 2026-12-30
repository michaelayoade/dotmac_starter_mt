"""A contractor's work paid by another application, the sending side. Not run."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionRefused, SaidRefusal
from dotmac_payables import contractor_work, visits
from dotmac_payables.models import ContractorWorkShare
from dotmac_payables.records import (
    ContractorMoney,
    ContractorWork,
    SupplierBill,
    SupplierTerms,
    SupplierVisit,
    VisitStanding,
    WorkState,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.test_payables_supplier_payments import TENANT, db  # noqa: F401
from tests.unit.test_visit_billing import AT, VENDOR, _Source, _Visit

BY = uuid.uuid4()


@pytest.fixture
def away(db: Session, monkeypatch: pytest.MonkeyPatch) -> _Source:  # noqa: F811
    """Supplier money leaves from "fin"; two approved visits of one company."""
    source = _Source()
    monkeypatch.setattr(
        visits,
        "_asked",
        lambda point: source if point == visits.VISIT_SOURCE else None,
    )
    db.add(SupplierTerms(id=uuid.uuid4(), tenant_id=TENANT, supplier=VENDOR))
    db.add(
        ContractorMoney(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            application="fin",
            switched_at=AT - timedelta(days=1),
        )
    )
    db.flush()
    return source


def _ctx(db: Session) -> Any:  # noqa: F811
    return SimpleNamespace(
        db=db,
        tenant_id=TENANT,
        now=datetime(2026, 12, 9, tzinfo=UTC),
        actor=SimpleNamespace(id=BY),
    )


def _lines(db: Session) -> list[ContractorWork]:  # noqa: F811
    return list(db.scalars(select(ContractorWork).order_by(ContractorWork.number)))


def _sent(db: Session, source: _Source) -> _Visit:  # noqa: F811
    visit = source.held[0]
    contractor_work.approved(db, TENANT, visit)
    return visit


def test_the_approval_writes_the_line_in_the_same_save(db, away) -> None:  # noqa: F811
    visit = _sent(db, away)

    (line,) = _lines(db)
    shared = db.get_one(ContractorWorkShare, line.id)
    assert (line.visit_id, line.state, line.tick_only) == (
        visit.id,
        WorkState.APPROVED,
        False,
    )
    assert (shared.application, shared.net) == ("fin", Decimal("10000"))


def test_said_again_is_one_line(db, away) -> None:  # noqa: F811
    visit = _sent(db, away)
    contractor_work.approved(db, TENANT, visit)
    contractor_work.catch_up(db, TENANT)

    assert [r.number for r in _lines(db)] == ["WO-1", "WO-2"]


def test_an_unnamed_contractor_never_leaves(db, away) -> None:  # noqa: F811
    nobody = _Visit(uuid.uuid4(), "WO-9", Decimal("1"), payee_id=None)

    with pytest.raises(ConflictError, match="supplier first"):
        contractor_work.approved(db, TENANT, nobody)
    assert _lines(db) == []


def test_silence_is_never_a_release(db, away) -> None:  # noqa: F811
    """The link drops between their read and their answer: nothing says whether
    they have it, so nothing here takes it back."""
    visit = _sent(db, away)
    road = contractor_work.WorkRoad()

    with pytest.raises(ConflictError, match="Ask it back"):
        road.release(db, TENANT, visit.id)
    assert road.stands(db, TENANT, visit.id)


def test_two_presses_ask_once(db, away) -> None:  # noqa: F811
    visit = _sent(db, away)
    for _ in range(2):
        contractor_work.ask_back(db, TENANT, visit.id, "send_back", "Bad", BY, AT)

    (line,) = _lines(db)
    assert (line.asked, line.press, line.state) == (
        1,
        "send_back",
        WorkState.ASKED_BACK,
    )
    assert "waiting for their answer" in contractor_work.waiting_for(
        db, TENANT, visit.id
    )


def test_left_approved_and_asked_again_is_another_asking(db, away) -> None:  # noqa: F811
    visit = _sent(db, away)
    contractor_work.ask_back(db, TENANT, visit.id, "send_back", "Bad", BY, AT)
    contractor_work.leave(db, TENANT, visit.id)
    (line,) = _lines(db)
    assert (line.state, line.press) == (WorkState.APPROVED, None)

    contractor_work.ask_back(db, TENANT, visit.id, "send_back", "Bad", BY, AT)
    assert db.get_one(ContractorWorkShare, line.id).request == 2


def test_it_comes_back_only_when_every_line_is_released(db, away) -> None:  # noqa: F811
    _sent(db, away)
    switch = contractor_work.switch(db, TENANT)
    assert switch is not None

    contractor_work.bring_back(_ctx(db), switch.id, {})

    assert switch.application == "fin"
    assert switch.returning_since is not None
    assert {r.state for r in _lines(db)} == {WorkState.ASKED_BACK}
    with pytest.raises(ConflictError, match="coming back"):
        contractor_work.leave(db, TENANT, _lines(db)[0].visit_id)

    for line in _lines(db):
        line.state = WorkState.ENDED
    db.flush()
    contractor_work.bring_back(_ctx(db), switch.id, {})

    assert switch.application is None
    assert switch.back_at is not None


def test_no_new_line_while_it_is_coming_back(db, away) -> None:  # noqa: F811
    switch = contractor_work.switch(db, TENANT)
    assert switch is not None
    switch.returning_since = AT
    db.flush()

    contractor_work.approved(db, TENANT, away.held[0])

    assert _lines(db) == []


def test_the_switch_cannot_be_put_on_before_answers_are_received(db, away) -> None:  # noqa: F811
    with pytest.raises(ActionRefused):
        contractor_work.send_to(_ctx(db), {"paid_from": "fin"})


def test_what_is_open_here_is_named(db, away) -> None:  # noqa: F811
    db.add(
        SupplierBill(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            supplier=VENDOR,
            supplier_number="INV-1",
            billed_on=AT.date(),
            received_on=AT.date(),
            currency_code="NGN",
        )
    )
    db.flush()

    said = contractor_work._still_open(db, TENANT)

    assert said
    assert said[0].startswith("bills not booked")
    with pytest.raises((SaidRefusal, ActionRefused)):
        contractor_work.send_to(_ctx(db), {"paid_from": "fin"})


def test_a_visit_on_a_bill_here_is_never_sent(db, away) -> None:  # noqa: F811
    paid = away.held[0]
    row = SupplierVisit(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        visit_id=paid.id,
        visit_number=paid.number,
        installer=paid.installer_id,
        supplier=VENDOR,
        visit_day=paid.day,
        approved_at=paid.approved_at,
        currency_code="NGN",
        approved=paid.amount,
        standing=VisitStanding.WAITING,
        bill_id=uuid.uuid4(),
    )
    db.add(row)
    db.flush()  # born waiting, its first standing
    row.standing = VisitStanding.BILLED
    db.flush()

    contractor_work.catch_up(db, TENANT)

    assert [r.number for r in _lines(db)] == ["WO-2"]


def test_a_sent_visit_goes_on_no_bill_here(db, away) -> None:  # noqa: F811
    visit = _sent(db, away)
    row = SupplierVisit(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        visit_id=visit.id,
        visit_number=visit.number,
        installer=visit.installer_id,
        supplier=VENDOR,
        visit_day=visit.day,
        approved_at=visit.approved_at,
        currency_code="NGN",
        approved=visit.amount,
        standing=VisitStanding.WAITING,
    )
    db.add(row)
    db.flush()

    row.bill_id = uuid.uuid4()
    with pytest.raises(ConflictError, match="billed there"):
        db.flush()


def test_no_bill_is_booked_here_meanwhile(db, away) -> None:  # noqa: F811
    bill = SupplierBill(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        supplier=VENDOR,
        supplier_number="INV-2",
        billed_on=AT.date(),
        received_on=AT.date(),
        currency_code="NGN",
    )
    db.add(bill)
    db.flush()

    bill.status = "booked"
    with pytest.raises(ConflictError, match="not here"):
        db.flush()


def test_no_name_address_or_free_words_travel(db, away) -> None:  # noqa: F811
    _sent(db, away)
    (shared,) = db.scalars(select(ContractorWorkShare)).all()
    shared.approved_at = AT

    assert set(contractor_work._said(shared)) == set(contractor_work._FIELDS)
    assert not {"why", "name", "contractor_name", "kind"} & set(contractor_work._FIELDS)


def test_an_amount_taken_back_at_the_first_switch_is_asked_back(db, away) -> None:  # noqa: F811
    # D-1156: said as approved, and it no longer is
    taken = _sent(db, away)
    away.held.remove(taken)

    for _ in range(2):
        contractor_work.catch_up(db, TENANT)

    line = contractor_work.line(db, TENANT, taken.id)
    assert line is not None
    assert (line.state, line.asked, line.press, line.asked_by) == (
        WorkState.ASKED_BACK,
        1,
        None,
        None,
    )
    assert line.why == contractor_work._NOT_APPROVED


def test_the_job_asks_back_nothing_finance_paid(db, away) -> None:  # noqa: F811
    # D-1217: taken back in the first second, billed and paid there
    taken = _sent(db, away)
    away.held.remove(taken)
    (line,) = _lines(db)
    line.answer = "paid"
    db.flush()

    contractor_work.catch_up(db, TENANT)

    assert (line.state, line.asked) == (WorkState.APPROVED, 0)


def test_an_amount_not_approved_is_not_left_approved(db, away) -> None:  # noqa: F811
    taken = _sent(db, away)
    away.held.remove(taken)
    contractor_work.catch_up(db, TENANT)

    with pytest.raises(ConflictError, match="approve it again once it is released"):
        contractor_work.leave(db, TENANT, taken.id)
    assert _lines(db)[0].state == WorkState.ASKED_BACK
