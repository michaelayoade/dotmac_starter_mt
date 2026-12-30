"""An approved visit becomes a draft bill once (D-634).

Made-up: two visits of 10,000 and 5,000 before tax, one contractor.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from importlib import import_module
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.migrations.recorded import recording_migrations
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_surfaces import STAFF
from dotmac_payables import visit_actions, visits
from dotmac_payables.actions import (
    ADVANCE_ACTIONS,
    BILL_ACTIONS,
    CREDIT_ACTIONS,
    CREDIT_USE_ACTIONS,
    USE_ACTIONS,
)
from dotmac_payables.contracts import deferred_tax_release
from dotmac_payables.manifest import module as payables
from dotmac_payables.payments import PAYMENT_ACTIONS
from dotmac_payables.records import (
    SupplierBill,
    SupplierBillLine,
    SupplierCredit,
    SupplierCreditLine,
    SupplierTerms,
    SupplierVisit,
    VisitStanding,
)
from dotmac_payables.refunds import REFUND_ACTIONS
from dotmac_work_orders import wiring as work_order_wiring
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tests.unit.test_payables_supplier_payments import TENANT, db  # noqa: F401

VENDOR = uuid.uuid4()
OTHER_VENDOR = uuid.uuid4()
INSTALLER = uuid.uuid4()
DAY = date(2026, 12, 1)
AT = datetime(2026, 12, 2, tzinfo=UTC)


@dataclass(frozen=True)
class _Visit:
    id: uuid.UUID
    number: str
    amount: Decimal
    installer_id: uuid.UUID = INSTALLER
    day: date = DAY
    currency: str = "NGN"
    approved_at: datetime = AT
    payee_id: uuid.UUID | None = VENDOR
    own_staff: bool = False
    project_id: uuid.UUID | None = None
    #: A visit received from another application names it, and no installer.
    application: str = ""
    known_at: datetime | None = None


class _Source:
    def __init__(self) -> None:
        self.held = [
            _Visit(uuid.uuid4(), "WO-1", Decimal("10000")),
            _Visit(uuid.uuid4(), "WO-2", Decimal("5000")),
        ]

    def approved(self, db: Any, tenant_id: Any, ids: Any = None) -> list[_Visit]:  # noqa: F811
        return [v for v in self.held if ids is None or v.id in ids]


@pytest.fixture
def source(
    db: Session,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[_Source]:
    made = _Source()
    monkeypatch.setattr(
        visits,
        "_asked",
        lambda point: made if point == visits.VISIT_SOURCE else None,
    )
    monkeypatch.setattr(visits, "billing_on", lambda db, tenant_id: True)
    monkeypatch.setattr(visits, "_since", lambda db, tenant_id: None)
    monkeypatch.setattr(visits, "company_day", lambda db, tenant_id, now: DAY)
    db.add(SupplierTerms(id=uuid.uuid4(), tenant_id=TENANT, supplier=VENDOR))
    db.flush()
    yield made


def _rows(db: Session) -> list[SupplierVisit]:  # noqa: F811
    return list(db.scalars(select(SupplierVisit).order_by(SupplierVisit.visit_number)))


def _drafted(db: Session) -> SupplierBill:  # noqa: F811
    visits.refresh(db, TENANT)
    (group,) = visits.ready(db, TENANT)
    return db.get_one(SupplierBill, visits.draft(db, TENANT, AT, group))


def test_one_row_for_each_visit_however_often_it_is_read(db, source) -> None:  # noqa: F811
    visits.refresh(db, TENANT)
    visits.refresh(db, TENANT)
    assert [r.visit_number for r in _rows(db)] == ["WO-1", "WO-2"]


def test_the_draft_says_no_tax_and_bills_each_visit_once(db, source) -> None:  # noqa: F811
    bill = _drafted(db)
    lines = db.scalars(
        select(SupplierBillLine).where(SupplierBillLine.bill == bill.id)
    ).all()
    assert sorted(x.unit_price for x in lines) == [Decimal("5000"), Decimal("10000")]
    assert {x.tax for x in lines} == {Decimal(0)}
    assert bill.visit_sheet
    assert bill.status == "draft"
    visits.refresh(db, TENANT)
    assert visits.ready(db, TENANT) == []


def test_sent_back_and_approved_again_makes_no_second_line(db, source) -> None:  # noqa: F811
    bill = _drafted(db)
    later = datetime(2026, 12, 9, tzinfo=UTC)
    source.held[0] = replace(source.held[0], amount=Decimal("12000"), approved_at=later)
    visits.refresh(db, TENANT)
    assert visits.ready(db, TENANT) == []
    assert "approval of visit WO-1 changed" in (visits.why_not_booked(db, bill) or "")


def test_our_sheet_is_not_booked_while_the_setting_is_no(db, source) -> None:  # noqa: F811
    bill = _drafted(db)
    assert "contractor's own invoice" in (visits.why_not_booked(db, bill) or "")


def test_a_cancelled_draft_frees_its_visits_for_a_person(db, source) -> None:  # noqa: F811
    bill = _drafted(db)
    bill.status = "cancelled"
    db.flush()
    assert {r.standing for r in _rows(db)} == {VisitStanding.SET_ASIDE}
    assert {r.bill_id for r in _rows(db)} == {None}
    visits.refresh(db, TENANT)
    assert visits.ready(db, TENANT) == []


def test_approved_before_the_switch_waits_for_a_tick(
    db,  # noqa: F811
    source,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        visits, "_since", lambda db, tenant_id: datetime(2026, 12, 3, tzinfo=UTC)
    )
    visits.refresh(db, TENANT)
    assert visits.ready(db, TENANT) == []
    (group,) = visits.ready(db, TENANT, [_rows(db)[0].id])
    assert group.total == Decimal("10000")


def test_own_staff_are_never_billed(db, source) -> None:  # noqa: F811
    source.held = [replace(v, payee_id=None, own_staff=True) for v in source.held]
    visits.refresh(db, TENANT)
    # no copy of what they earn is kept here (D-1733)
    assert _rows(db) == []
    assert visits.ready(db, TENANT) == []


def test_a_row_that_stood_for_a_contractor_keeps_its_figures(db, source) -> None:  # noqa: F811
    visits.refresh(db, TENANT)
    source.held = [
        replace(v, payee_id=None, own_staff=True, amount=Decimal("1"), approved_at=AT)
        for v in source.held
    ]
    visits.refresh(db, TENANT)
    assert [(r.standing, r.supplier, r.approved) for r in _rows(db)] == [
        (VisitStanding.SALARY, None, Decimal("10000")),
        (VisitStanding.SALARY, None, Decimal("5000")),
    ]


def test_the_step_drops_only_copies_not_on_a_bill(db, source) -> None:  # noqa: F811
    step = import_module("dotmac_payables.migrations.versions.pa_0033_own_visit_copies")
    more = (3, 4, 5, 6, 7)
    source.held += [_Visit(uuid.uuid4(), f"WO-{n}", Decimal("1")) for n in more]
    visits.refresh(db, TENANT)
    copy, billed, carried, received, contractors, back, spoken = _rows(db)
    for row in (copy, billed, carried, received, spoken):
        row.standing = VisitStanding.SALARY
    billed.bill_id, carried.carried_by = uuid.uuid4(), uuid.uuid4()
    received.application = "made up"
    back.standing, back.supplier = VisitStanding.NOT_APPROVED, None
    spoken.said_at = AT  # a person took a payment back
    db.flush()
    with recording_migrations(db.connection()):
        db.execute(text(step._COPIES))
    db.expire_all()
    assert [r.visit_number for r in _rows(db)] == [
        r.visit_number for r in (billed, carried, received, contractors, spoken)
    ]


def test_a_company_the_installer_did_not_work_for_is_refused(db, source) -> None:  # noqa: F811
    db.add(SupplierTerms(id=uuid.uuid4(), tenant_id=TENANT, supplier=INSTALLER))
    db.flush()
    with pytest.raises(ConflictError):
        visits.PayeeRoad().payee(db, TENANT, INSTALLER, DAY, OTHER_VENDOR)


def test_above_the_approved_amounts_is_not_simply_booked(db, source) -> None:  # noqa: F811
    bill = _drafted(db)
    assert visits.over_approved(db, bill) is None
    line = db.scalars(
        select(SupplierBillLine).where(SupplierBillLine.bill == bill.id)
    ).first()
    assert line is not None
    line.unit_price += Decimal("1")
    db.flush()
    assert "send it for approval" in (visits.over_approved(db, bill) or "")


def test_the_schedule_is_off_until_someone_says_a_period(
    db,  # noqa: F811
    source,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said = {visits.VISIT_SCHEDULE.key: "off"}
    monkeypatch.setattr(visits, "_value", lambda db, tenant_id, spec: said[spec.key])
    visits.refresh(db, TENANT)
    assert visits.scheduled(db, TENANT, AT) == 0
    said[visits.VISIT_SCHEDULE.key] = "weekly"
    assert visits.scheduled(db, TENANT, AT) == 1
    assert visits.scheduled(db, TENANT, AT) == 0


def test_a_supplier_can_only_be_stricter_than_the_company(
    db,  # noqa: F811
    source,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said = {visits.SHEET_BOOKABLE.key: False, visits.VISIT_TOLERANCE.key: 0}
    monkeypatch.setattr(visits, "_value", lambda db, tenant_id, spec: said[spec.key])
    bill = _drafted(db)
    assert "switched off" in (visits.why_not_booked(db, bill) or "")
    said[visits.SHEET_BOOKABLE.key] = True
    assert visits.why_not_booked(db, bill) is None
    db.scalars(select(SupplierTerms)).one().needs_invoice = True
    db.flush()
    assert "own invoice is needed" in (visits.why_not_booked(db, bill) or "")


def _their_bill(db: Session, number: str) -> SupplierBill:  # noqa: F811
    bill = SupplierBill(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        supplier=VENDOR,
        supplier_number=number,
        billed_on=DAY,
        received_on=DAY,
        currency_code="NGN",
    )
    db.add(bill)
    db.flush()
    return bill


def test_their_bill_taken_back_leaves_the_visits_on_our_paid_sheet(
    db,  # noqa: F811
    source,
) -> None:
    sheet = _drafted(db)
    sheet.status = "booked"
    db.flush()
    theirs = _their_bill(db, "INV-9")
    visits.note(db, TENANT, theirs.id).difference_of = sheet.id
    theirs.status = "booked"
    db.flush()
    assert {r.bill_id for r in _rows(db)} == {theirs.id}
    theirs.status = "reversed"
    db.flush()
    assert {r.bill_id for r in _rows(db)} == {sheet.id}
    assert visits.ready(db, TENANT, [r.id for r in _rows(db)]) == []


def _further_visit(
    db: Session,  # noqa: F811
    source: _Source,
) -> tuple[SupplierBill, SupplierBill, SupplierVisit, SupplierVisit]:
    """Our paid sheet holds WO-1, their invoice of 15,000 takes its place, and
    WO-2 is approved after the sheet: (sheet, theirs, WO-1, WO-2)."""
    both = source.held
    source.held = both[:1]
    sheet = _drafted(db)
    sheet.status = "booked"
    db.flush()
    source.held = both
    visits.refresh(db, TENANT)
    theirs = _their_bill(db, "INV-D")
    db.add(
        SupplierBillLine(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            bill=theirs.id,
            line=1,
            description="Work",
            billed=Decimal(1),
            unit_price=Decimal(15000),
            expense_account="",
        )
    )
    visits.note(db, TENANT, theirs.id).difference_of = sheet.id
    db.flush()
    first, further = _rows(db)
    return sheet, theirs, first, further


def test_a_further_visit_on_their_cancelled_draft_is_not_on_our_paid_sheet(
    db,  # noqa: F811
    source,
) -> None:
    """D-1781: a draft that already holds the further visit."""
    sheet, theirs, first, further = _further_visit(db, source)
    further.bill_id, further.standing = theirs.id, VisitStanding.DRAFTED
    db.flush()
    theirs.status = "cancelled"
    db.flush()
    assert (first.bill_id, first.standing) == (sheet.id, VisitStanding.BILLED)
    assert (further.bill_id, further.standing) == (None, VisitStanding.SET_ASIDE)


def test_a_further_visit_said_paid_is_freed_when_their_bill_is_reversed(
    db,  # noqa: F811
    source,
) -> None:
    """D-1781: the sheet's own visit goes back (D-890), the further one is
    free and keeps its amount."""
    sheet, theirs, first, further = _further_visit(db, source)
    theirs.status = "booked"
    db.flush()
    visit_actions.this_booked_bill(_ctx(db), further.id, _said(theirs))
    assert (further.bill_id, further.standing) == (theirs.id, VisitStanding.BILLED)
    theirs.status = "reversed"
    db.flush()
    assert (first.bill_id, first.standing) == (sheet.id, VisitStanding.BILLED)
    assert (further.bill_id, further.standing) == (None, VisitStanding.SET_ASIDE)
    assert (further.said_bill, further.approved) == (None, Decimal("5000"))
    (group,) = visits.ready(db, TENANT, [further.id])
    assert group.total == Decimal("5000")


def test_a_further_visit_is_not_put_on_the_draft_that_takes_a_sheets_place(
    db,  # noqa: F811
    source,
) -> None:
    """D-1781."""
    _, theirs, _, further = _further_visit(db, source)
    with pytest.raises(ActionRefused, match="on_difference"):
        visit_actions.on_invoice(_ctx(db), further.id, {"bill": str(theirs.id)})
    assert (further.bill_id, further.standing) == (None, VisitStanding.WAITING)


def test_a_bill_booked_before_the_approval_is_asked_about_on_our_sheet(
    db,  # noqa: F811
    source,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said = {visits.SHEET_BOOKABLE.key: True, visits.VISIT_TOLERANCE.key: 0}
    monkeypatch.setattr(visits, "_value", lambda db, tenant_id, spec: said[spec.key])
    theirs = _their_bill(db, "INV-1")
    theirs.status = "booked"
    db.flush()
    sheet = _drafted(db)
    assert theirs.number in (visits.why_not_booked(db, sheet) or "")
    note = visits.note(db, TENANT, sheet.id)
    note.not_for_digest = visits.earlier_digest(db, sheet)
    db.flush()
    assert visits.why_not_booked(db, sheet) is None


def test_their_vat_invoice_takes_the_paid_sheets_credit_as_money(
    db,  # noqa: F811
    source,
) -> None:
    """D-888. Sheet 100 paid; their invoice 100 and 7.50 tax claimed at payment."""
    theirs = _their_bill(db, "INV-888")
    credit = SupplierCredit(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        number="SC-888",
        supplier=VENDOR,
        supplier_number="OWN-1-BACK",
        credited_on=DAY,
        currency_code="NGN",
    )
    db.add(credit)
    db.flush()
    visits.note(db, TENANT, theirs.id).difference_credit = credit.id
    db.flush()
    note = SimpleNamespace(
        tenant_id=TENANT, number=credit.number.upper(), original_invoice_id=uuid.uuid4()
    )

    def invoice(bill_id: uuid.UUID) -> Any:
        return SimpleNamespace(
            id=uuid.uuid4(), procurement_ref=f"supplier_bill:{bill_id}"
        )

    assert visits.paid_sheet_rest(db, note, invoice(theirs.id))
    assert not visits.paid_sheet_rest(db, note, invoice(uuid.uuid4()))
    assert deferred_tax_release(
        Decimal("7.50"), Decimal("100"), Decimal("107.50"), 2
    ) == Decimal("6.98")


@pytest.mark.parametrize(
    ("subtotal", "total", "set_off", "paid_on_sheet", "pay", "taxed"),
    [
        # nothing beyond what the sheet's payment was taxed on
        ("100", "107.50", "100", "100", "7.50", "0"),
        # their 120 and 9 tax: only the 20 above our sheet
        ("120", "129", "100", "100", "29", "20"),
        # the sheet was paid in part: the rest was set on the sheet itself
        ("100", "107.50", "40", "40", "67.50", "60"),
        # the sheet was never paid in cash: nothing was kept back yet
        ("100", "107.50", "100", "0", "7.50", "100"),
    ],
)
def test_tax_is_not_kept_back_twice_on_their_bill(
    monkeypatch: pytest.MonkeyPatch,
    subtotal: str,
    total: str,
    set_off: str,
    paid_on_sheet: str,
    pay: str,
    taxed: str,
) -> None:
    """D-889: the arithmetic, with the three sums read given."""
    said = SimpleNamespace(difference_of=uuid.uuid4(), difference_credit=uuid.uuid4())
    monkeypatch.setattr(visits, "note_of", lambda _db, tenant_id, bill_id: said)
    read = iter([uuid.uuid4(), Decimal(set_off), Decimal(paid_on_sheet)])
    fake = SimpleNamespace(
        get=lambda model, key: SimpleNamespace(number="SC-889"),
        scalar=lambda statement: next(read),
    )
    invoice = SimpleNamespace(
        id=uuid.uuid4(), subtotal=Decimal(subtotal), total_amount=Decimal(total)
    )
    found = visits.taxed_part(fake, TENANT, uuid.uuid4(), invoice, Decimal(pay))
    assert found == Decimal(taxed)


@pytest.mark.parametrize("billed", [True, False])
def test_a_booked_bill_keeps_the_amount_approved(
    monkeypatch: pytest.MonkeyPatch, billed: bool
) -> None:
    """D-908: taking the visit's approval back doesn't open an amount billed."""
    row = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        material_booked_at=AT,
        earning_approved_at=AT,
    )
    monkeypatch.setattr(work_order_wiring, "object_session", lambda row: db_stub)
    monkeypatch.setattr(work_order_wiring, "keep", lambda *a, **k: None)
    monkeypatch.setattr(
        work_order_wiring,
        "stands_elsewhere",
        lambda row: billed,
    )
    db_stub = SimpleNamespace(connection=lambda: None)
    work_order_wiring._approval_taken_back(None, row, None, AT)
    assert row.material_booked_at is None
    assert row.earning_approved_at == (AT if billed else None)


def test_not_for_visits_said_before_the_approval_is_asked_again(
    db,  # noqa: F811
    source,
) -> None:
    """D-923. Booked and answered on the 1st, the visits approved on the 2nd."""
    theirs = _their_bill(db, "INV-923")
    note = visits.note(db, TENANT, theirs.id)
    note.not_for_digest = "said"
    note.not_for_at = datetime(2026, 12, 1, tzinfo=UTC)
    theirs.status = "booked"
    db.flush()
    sheet = _drafted(db)
    assert [b.id for b in visits.earlier_bills(db, sheet)] == [theirs.id]
    note.not_for_at = datetime(2026, 12, 3, tzinfo=UTC)
    db.flush()
    assert visits.earlier_bills(db, sheet) == []


# -------------------------------------------------- taking a visit off a bill


def _line_of(db: Session, row: SupplierVisit) -> SupplierBillLine:  # noqa: F811
    return db.get_one(SupplierBillLine, row.line_id)


def test_a_visit_on_a_booked_bill_does_not_come_off(db, source) -> None:  # noqa: F811
    bill = _drafted(db)
    bill.status = "booked"
    db.flush()
    visit = source.held[0].id
    road = visits.BilledRoad()
    assert "reverse that bill first" in road.why_held(db, TENANT, visit)
    with pytest.raises(ConflictError, match="reverse that bill first"):
        road.release(db, TENANT, visit)
    assert {r.bill_id for r in _rows(db)} == {bill.id}


def test_a_waiting_bill_keeps_its_visits(db, source) -> None:  # noqa: F811
    bill = _drafted(db)
    bill.status = "waiting"
    db.flush()
    with pytest.raises(ConflictError, match="send that bill back first"):
        visits.BilledRoad().release(db, TENANT, source.held[0].id)


def test_an_untouched_draft_lets_one_visit_go_after_another(
    db,  # noqa: F811
    source,
) -> None:
    bill = _drafted(db)
    road = visits.BilledRoad()
    assert road.why_held(db, TENANT, source.held[0].id) == ""
    road.release(db, TENANT, source.held[0].id)
    first, second = _rows(db)
    assert (first.bill_id, first.standing) == (None, VisitStanding.NOT_APPROVED)
    assert not first.by_hand
    assert second.bill_id == bill.id
    # read back from the database, the draft is still one nobody touched
    db.expire_all()
    road.release(db, TENANT, source.held[1].id)
    assert {r.bill_id for r in _rows(db)} == {None}
    left = db.scalars(
        select(SupplierBillLine).where(SupplierBillLine.bill == bill.id)
    ).all()
    assert left == []


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("description", "Changed by a person"),
        ("project_id", uuid.uuid4()),
        ("unit_price", Decimal("9000")),
        ("explanation", "Changed on the bill itself"),
    ],
)
def test_a_draft_a_person_changed_is_left_alone(
    db,  # noqa: F811
    source,
    field: str,
    value: Any,
) -> None:
    bill = _drafted(db)
    row = _rows(db)[0]
    changed = bill if field == "explanation" else _line_of(db, row)
    setattr(changed, field, value)
    db.flush()
    with pytest.raises(ConflictError, match="a person changed"):
        visits.BilledRoad().release(db, TENANT, row.visit_id)
    assert _line_of(db, row) is not None
    group = visits.Group(VENDOR, "NGN", (), Decimal(0))
    assert visits._open_sheet(db, TENANT, group) is None


@pytest.mark.parametrize(
    "change",
    [
        {"approved_at": datetime(2026, 12, 9, tzinfo=UTC)},
        {"amount": Decimal("12000")},
        {"currency": "USD"},
        {"payee_id": OTHER_VENDOR},
        {"own_staff": True, "payee_id": None},
    ],
)
def test_a_draft_reads_the_visit_again_under_its_lock(
    db,  # noqa: F811
    source,
    change: dict[str, Any],
) -> None:
    visits.refresh(db, TENANT)
    (group,) = visits.ready(db, TENANT)
    source.held[0] = replace(source.held[0], **change)
    with pytest.raises(ConflictError, match="changed meanwhile"):
        visits.draft(db, TENANT, AT, group)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("standing", VisitStanding.NOT_APPROVED),
        ("supplier", OTHER_VENDOR),
        ("by_hand", True),
    ],
)
def test_a_draft_checks_the_register_again_too(
    db,  # noqa: F811
    source,
    field: str,
    value: Any,
) -> None:
    visits.refresh(db, TENANT)
    (group,) = visits.ready(db, TENANT)
    setattr(_rows(db)[0], field, value)
    db.flush()
    with pytest.raises(ConflictError, match="changed meanwhile"):
        visits.draft(db, TENANT, AT, group)


def test_bill_all_never_takes_what_needs_a_tick(db, source) -> None:  # noqa: F811
    visits.refresh(db, TENANT)
    _rows(db)[0].by_hand = True
    db.flush()
    ids = [r.id for r in _rows(db)]
    (group,) = visits.ready(db, TENANT, ids, ticked=False)
    assert group.total == Decimal("5000")
    assert not group.ticked
    (ticked,) = visits.ready(db, TENANT, ids)
    assert ticked.total == Decimal("15000")


@pytest.mark.parametrize("may", [True, False])
def test_an_approved_amount_is_sent_back_by_who_may_approve_it(
    monkeypatch: pytest.MonkeyPatch, may: bool
) -> None:
    row = SimpleNamespace(earning_approved_at=AT)
    locked = SimpleNamespace(tenant_id=TENANT, actor_id=str(uuid.uuid4()))
    monkeypatch.setattr(work_order_wiring, "held_by_bill", lambda row: "")
    monkeypatch.setattr(work_order_wiring, "object_session", lambda row: object())
    monkeypatch.setattr(work_order_wiring, "_may_approve_amounts", lambda *a: may)
    monkeypatch.setattr(
        work_order_wiring,
        "roles_with",
        stand_in(work_order_wiring.roles_with, lambda *a: ("head_of_finance",)),
    )
    said = work_order_wiring._not_sent_back(locked, row)
    if may:
        assert said is None
    else:
        assert "head_of_finance" in (said or "")


def test_booking_asking_and_paying_are_a_persons() -> None:
    for command in (
        BILL_ACTIONS["book"],
        BILL_ACTIONS["ask"],
        PAYMENT_ACTIONS["approve"],
        PAYMENT_ACTIONS["pay"],
        CREDIT_ACTIONS["book"],
        CREDIT_USE_ACTIONS["apply"],
        ADVANCE_ACTIONS["pay"],
        USE_ACTIONS["apply"],
        REFUND_ACTIONS["record"],
    ):
        assert command.person_only
    for reported in (
        PAYMENT_ACTIONS["pay"],
        ADVANCE_ACTIONS["pay"],
        REFUND_ACTIONS["record"],
    ):
        assert reported.on_report


@pytest.mark.parametrize(
    ("approved", "may", "refused"),
    [(AT, False, True), (AT, True, False), (None, False, False)],
)
def test_taking_the_approval_back_needs_the_amount_right_only_with_an_amount(
    monkeypatch: pytest.MonkeyPatch,
    approved: datetime | None,
    may: bool,
    refused: bool,
) -> None:
    row = SimpleNamespace(earning_approved_at=approved)
    locked = SimpleNamespace(tenant_id=TENANT, actor_id=str(uuid.uuid4()))
    monkeypatch.setattr(work_order_wiring, "object_session", lambda row: object())
    monkeypatch.setattr(work_order_wiring, "_may_approve_amounts", lambda *a: may)
    monkeypatch.setattr(
        work_order_wiring,
        "roles_with",
        stand_in(work_order_wiring.roles_with, lambda *a: ("head_of_finance",)),
    )
    said = work_order_wiring._amount_right(locked, row)
    assert ("head_of_finance" in (said or "")) is refused


def test_standing_paid_is_another_question_than_the_cost(db, source) -> None:  # noqa: F811
    bill = _drafted(db)
    road = visits.BilledRoad()
    visit = source.held[0].id
    assert not road.stands(db, TENANT, visit)
    bill.status = "booked"
    db.flush()
    assert road.stands(db, TENANT, visit)


# ------------------------------------------------- earlier bills, asked always


def _ctx(db: Session) -> Any:  # noqa: F811
    return SimpleNamespace(
        db=db, tenant_id=TENANT, actor_id="made-up", now=AT, can=lambda right: True
    )


def _booked_earlier(db: Session, number: str, net: str) -> SupplierBill:  # noqa: F811
    bill = _their_bill(db, number)
    db.add(
        SupplierBillLine(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            bill=bill.id,
            line=1,
            description="Work",
            billed=Decimal(1),
            unit_price=Decimal(net),
            expense_account="",
        )
    )
    bill.status = "booked"
    db.flush()
    return bill


def test_their_invoice_on_our_draft_is_asked_about_earlier_bills(
    db,  # noqa: F811
    source,
) -> None:
    earlier = _booked_earlier(db, "INV-A", "10000")
    sheet = _drafted(db)
    sheet.visit_sheet = False  # as after "Enter their invoice"
    db.flush()
    assert [b.id for b in visits.earlier_bills(db, sheet)] == [earlier.id]


def test_an_answer_counts_from_when_the_approval_was_known_here(
    db,  # noqa: F811
    source,
) -> None:
    source.held = [
        replace(v, known_at=datetime(2026, 12, 12, tzinfo=UTC)) for v in source.held
    ]
    earlier = _booked_earlier(db, "INV-B", "20000")
    note = visits.note(db, TENANT, earlier.id)
    note.not_for_digest = "said"
    note.not_for_at = datetime(2026, 12, 6, tzinfo=UTC)
    db.flush()
    sheet = _drafted(db)
    assert [b.id for b in visits.earlier_bills(db, sheet)] == [earlier.id]


def test_it_is_this_booked_bill(db, source) -> None:  # noqa: F811
    earlier = _booked_earlier(db, "INV-C", "10000")
    sheet = _drafted(db)
    first, second = _rows(db)
    said = {"bill": str(earlier.id), "how_known": "made up"}
    visit_actions.this_booked_bill(_ctx(db), first.id, said)
    assert (first.bill_id, first.standing) == (earlier.id, VisitStanding.BILLED)
    assert second.bill_id == sheet.id
    # the bill is for 10,000: it paid no second visit
    with pytest.raises(ActionRefused):
        visit_actions.this_booked_bill(_ctx(db), second.id, said)
    earlier.status = "reversed"
    db.flush()
    assert first.bill_id is None
    assert first.standing == VisitStanding.SET_ASIDE


# ------------------------------------------------------------- received visits


def _received(source: _Source, **said: Any) -> None:
    source.held = [
        replace(v, installer_id=None, application="made-up app", **said)
        for v in source.held
    ]


def test_a_received_visit_has_no_installer_and_nobody_is_chosen(
    db,  # noqa: F811
    source,
) -> None:
    _received(source, payee_id=None)
    visits.refresh(db, TENANT)
    row = _rows(db)[0]
    assert (row.installer, row.application) == (None, "made-up app")
    assert row.standing == VisitStanding.NO_PAYEE
    with pytest.raises(ActionRefused):
        visit_actions.who_is_paid(_ctx(db), row.id, {"paid_company": str(VENDOR)})


def test_a_received_visits_company_is_the_sources_word(
    db,  # noqa: F811
    source,
) -> None:
    _received(source)
    bill = _drafted(db)
    # the match was undone there: nobody is named any more
    _received(source, payee_id=None)
    assert "matched to another company" in (visits.why_not_booked(db, bill) or "")


def test_a_free_received_visit_drops_the_company_it_had(
    db,  # noqa: F811
    source,
) -> None:
    _received(source)
    visits.refresh(db, TENANT)
    _received(source, payee_id=None)
    visits.refresh(db, TENANT)
    assert {(r.supplier, r.standing) for r in _rows(db)} == {
        (None, VisitStanding.NO_PAYEE)
    }


def test_a_row_written_by_another_at_once_is_read_again(
    db,  # noqa: F811
    source,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real, tries = visits._bring_up, []

    def once_taken(*args: Any) -> int:
        tries.append(1)
        if len(tries) == 1:
            raise IntegrityError("insert", {}, Exception("taken"))
        return real(*args)

    monkeypatch.setattr(visits, "_bring_up", once_taken)
    assert visits.refresh(db, TENANT) == 2
    assert len(tries) == 2


# ------------------------------------------------- one number for a supplier


@pytest.mark.parametrize("held", ["draft", "waiting", "booked"])
def test_a_suppliers_number_is_held_by_every_live_bill(
    db,  # noqa: F811
    source,
    held: str,
) -> None:
    first = _their_bill(db, "INV 9-1")
    first.status = held
    db.flush()
    with pytest.raises(ConflictError, match="already on a bill"):
        _their_bill(db, "inv-91")


def test_a_cancelled_bill_frees_its_number(db, source) -> None:  # noqa: F811
    first = _their_bill(db, "INV-10")
    first.status = "cancelled"
    db.flush()
    _their_bill(db, "INV-10")


# ------------------------------------------------------- two presses at once


def test_the_booking_of_another_is_seen_by_who_takes_the_approval_back(
    db,  # noqa: F811
    source,
) -> None:
    bill = _drafted(db)
    assert bill.status == "draft"
    # booked by another press: what this session holds still says draft
    db.execute(
        update(SupplierBill)
        .where(SupplierBill.id == bill.id)
        .values(status="booked")
        .execution_options(synchronize_session=False)
    )
    assert visits.BilledRoad().stands(db, TENANT, source.held[0].id)


def test_a_visit_billed_between_the_two_reads_is_refused(
    db,  # noqa: F811
    source,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    visits.refresh(db, TENANT)
    real = visits._row

    def moved_meanwhile(*args: Any, lock: bool = False) -> Any:
        row = real(*args, lock=lock)
        if lock:
            row.bill_id = uuid.uuid4()
        return row

    monkeypatch.setattr(visits, "_row", moved_meanwhile)
    with pytest.raises(ConflictError, match="press again"):
        visits.BilledRoad().stands(db, TENANT, source.held[0].id)


# ------------------------------------------- what "It is this booked bill" asks


def _said(bill: SupplierBill) -> dict[str, str]:
    return {"bill": str(bill.id), "how_known": "made up"}


def test_a_credited_bill_has_not_paid_the_visit(db, source) -> None:  # noqa: F811
    earlier = _booked_earlier(db, "INV-D", "20000")
    credit = SupplierCredit(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        supplier=VENDOR,
        supplier_number="CR-1",
        credited_on=DAY,
        bill=earlier.id,
        currency_code="NGN",
        liability_account="",
        explanation="made up",
    )
    db.add(credit)
    db.add(
        SupplierCreditLine(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            credit=credit.id,
            line=1,
            description="all of it",
            credited=Decimal(1),
            unit_price=Decimal(20000),
            tax=Decimal(0),
            expense_account="",
        )
    )
    db.flush()
    credit.status = "booked"
    visits.refresh(db, TENANT)
    first = _rows(db)[0]
    with pytest.raises(ActionRefused):
        visit_actions.this_booked_bill(_ctx(db), first.id, _said(earlier))
    assert first.bill_id is None


def test_a_visit_whose_approval_is_gone_is_not_said_paid(db, source) -> None:  # noqa: F811
    earlier = _booked_earlier(db, "INV-E", "20000")
    visits.refresh(db, TENANT)
    first = _rows(db)[0]
    source.held = source.held[1:]
    with pytest.raises(ActionRefused):
        visit_actions.this_booked_bill(_ctx(db), first.id, _said(earlier))


def test_it_was_not_this_bill_takes_it_back_and_says_why(db, source) -> None:  # noqa: F811
    earlier = _booked_earlier(db, "INV-F", "20000")
    visits.refresh(db, TENANT)
    first = _rows(db)[0]
    wrong = {"wrong_because": "it paid other work"}
    with pytest.raises(ActionRefused):
        visit_actions.not_this_bill(_ctx(db), first.id, wrong)
    visit_actions.this_booked_bill(_ctx(db), first.id, _said(earlier))
    assert (first.said_by, first.said_why) == ("made-up", "made up")
    visit_actions.not_this_bill(_ctx(db), first.id, wrong)
    assert (first.bill_id, first.standing) == (None, VisitStanding.SET_ASIDE)
    assert first.said_why == "it paid other work"
    assert earlier.status == "booked"
    # pressed twice: the second finds nothing to take back
    with pytest.raises(ActionRefused):
        visit_actions.not_this_bill(_ctx(db), first.id, wrong)


# -------------------------------------------- one earlier bill, two visits


def test_a_bill_said_to_have_paid_one_visit_is_still_asked_for_the_other(
    db,  # noqa: F811
    source,
) -> None:
    earlier = _booked_earlier(db, "INV-G", "20000")
    sheet = _drafted(db)
    first, second = _rows(db)
    visit_actions.this_booked_bill(_ctx(db), first.id, _said(earlier))
    assert [b.id for b in visits.earlier_bills(db, sheet)] == [earlier.id]
    assert second.bill_id == sheet.id
    # its visits take up the bill: nothing is left to ask about
    line = db.scalars(
        select(SupplierBillLine).where(SupplierBillLine.bill == earlier.id)
    ).one()
    line.unit_price = Decimal("10000")
    db.flush()
    assert visits.earlier_bills(db, sheet) == []


def test_a_visit_on_a_draft_of_their_invoice_is_sent_to_take_it_off(
    db,  # noqa: F811
    source,
) -> None:
    earlier = _booked_earlier(db, "INV-H", "20000")
    sheet = _drafted(db)
    sheet.visit_sheet = False  # as after "Enter their invoice"
    db.flush()
    with pytest.raises(ActionRefused, match="on_theirs"):
        visit_actions.this_booked_bill(_ctx(db), _rows(db)[0].id, _said(earlier))


# ------------------------------------------- a project has a visit's cost once

PROJECT, OTHER_PROJECT = uuid.uuid4(), uuid.uuid4()


def _of_a_project(source: _Source) -> None:
    source.held = [replace(source.held[0], project_id=PROJECT)]


def _billed(db: Session, source: _Source) -> bool:  # noqa: F811
    return source.held[0].id in visits.BilledRoad().billed(db, TENANT)


def test_a_line_of_our_sheet_moved_to_another_project_counts_there(
    db,  # noqa: F811
    source,
) -> None:
    _of_a_project(source)
    bill = _drafted(db)
    (line,) = db.scalars(
        select(SupplierBillLine).where(SupplierBillLine.bill == bill.id)
    ).all()
    line.project_id = OTHER_PROJECT
    bill.status = "booked"
    db.flush()
    assert _billed(db, source)


def _typed(
    db: Session,  # noqa: F811
    source: _Source,
    *lines: tuple[str, Any, Any],
    work_line: int | None = None,
) -> None:
    """A booked bill of (amount, project, order line), said to have paid."""
    bill = _their_bill(db, "INV-P")
    for number, (amount, project, order_line) in enumerate(lines, start=1):
        db.add(
            SupplierBillLine(
                id=uuid.uuid4(),
                tenant_id=TENANT,
                bill=bill.id,
                line=number,
                description="made up",
                billed=Decimal(1),
                unit_price=Decimal(amount),
                expense_account="",
                project_id=project,
                order_line=order_line,
            )
        )
    bill.status = "booked"
    db.flush()
    visits.refresh(db, TENANT)
    said: dict[str, Any] = {**_said(bill), "work_line": work_line}
    visit_actions.this_booked_bill(_ctx(db), _rows(db)[0].id, said)


def test_a_bill_for_the_projects_order_counts_it_without_naming_it(
    db,  # noqa: F811
    source,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ordered = uuid.uuid4()
    monkeypatch.setattr(
        visits, "bound_project_lines", lambda: lambda *a: frozenset({ordered})
    )
    _of_a_project(source)
    _typed(db, source, ("10000", None, ordered))
    assert _billed(db, source)


@pytest.mark.parametrize(("work_on", "counted"), [(None, False), (PROJECT, True)])
def test_cable_on_the_project_does_not_carry_the_work(
    db,  # noqa: F811
    source,
    work_on: uuid.UUID | None,
    counted: bool,
) -> None:
    _of_a_project(source)
    lines = (("2000", PROJECT, None), ("10000", work_on, None))
    _typed(db, source, *lines, work_line=2)
    assert _billed(db, source) is counted


# ------------------------------------------- numbers that start again each year


def _numbered(db: Session, number: str, billed_on: date) -> SupplierBill:  # noqa: F811
    bill = _their_bill(db, f"first-{uuid.uuid4()}")
    bill.billed_on, bill.supplier_number = billed_on, number
    db.flush()
    return bill


def _restarts(db: Session) -> None:  # noqa: F811
    db.scalars(select(SupplierTerms)).one().number_restarts_yearly = True
    db.flush()


@pytest.mark.parametrize("yearly", [False, True])
def test_the_same_number_in_another_year(db, source, yearly: bool) -> None:  # noqa: F811
    if yearly:
        _restarts(db)
    _numbered(db, "001", date(2026, 3, 1))
    if not yearly:
        with pytest.raises(ConflictError, match="already on a bill"):
            _numbered(db, "0-01", date(2027, 3, 1))
        return
    second = _numbered(db, "0-01", date(2027, 3, 1))
    with pytest.raises(ConflictError, match="already on a bill"):
        _numbered(db, "001", date(2027, 9, 1))
    db.expire_all()  # drop what was refused
    # moved by its date into a year that holds the number
    second.billed_on = date(2026, 4, 1)
    with pytest.raises(ConflictError, match="already on a bill"):
        db.flush()


def test_two_of_one_year_in_one_save_are_refused(db, source) -> None:  # noqa: F811
    _restarts(db)
    for _ in range(2):
        db.add(
            SupplierBill(
                id=uuid.uuid4(),
                tenant_id=TENANT,
                supplier=VENDOR,
                supplier_number="002",
                billed_on=DAY,
                received_on=DAY,
                currency_code="NGN",
            )
        )
    with pytest.raises(ConflictError, match="already on a bill"):
        db.flush()


# ------------------------------------------- the line that is said (D-1089)


def test_of_two_lines_the_work_must_be_named(db, source) -> None:  # noqa: F811
    _of_a_project(source)
    with pytest.raises(ActionRefused) as refused:
        _typed(db, source, ("10000", PROJECT, None), ("100", None, None))
    assert refused.value.word == visit_actions._WHICH_LINE


@pytest.mark.parametrize(("line", "counted"), [(1, True), (2, False)])
def test_only_what_the_named_line_says_counts(
    db,  # noqa: F811
    source,
    line: int,
    counted: bool,
) -> None:
    # a line without a project is on no project, whatever stands beside it
    _of_a_project(source)
    lines = (("10000", PROJECT, None), ("10000", None, None))
    _typed(db, source, *lines, work_line=line)
    assert _billed(db, source) is counted


def test_booking_waits_for_the_line(db, source) -> None:  # noqa: F811
    _of_a_project(source)
    bill = _drafted(db)
    (row,) = _rows(db)
    row.line_id = None  # as where the carrying line has gone
    db.flush()
    assert "which line of the bill" in (visits.why_not_booked(db, bill) or "")


# ------------------------------------------- what is left, and what was said


def test_a_tolerance_hides_nothing_of_an_earlier_bill(
    db,  # noqa: F811
    source,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # D-1090: 10,500 naming 10,000; a tolerance of ten percent hid the rest
    monkeypatch.setattr(visits, "tolerance", stand_in(visits.tolerance, lambda *_: 10))
    earlier = _booked_earlier(db, "INV-T", "10500")
    sheet = _drafted(db)
    visit_actions.this_booked_bill(_ctx(db), _rows(db)[0].id, _said(earlier))
    assert [b.id for b in visits.earlier_bills(db, sheet)] == [earlier.id]


def test_a_bill_said_to_have_paid_is_taken_back_first(db, source) -> None:  # noqa: F811
    # D-1091: nobody is told to reverse a right bill to correct a label
    earlier = _booked_earlier(db, "INV-S", "10000")
    _drafted(db)
    first = _rows(db)[0]
    visit_actions.this_booked_bill(_ctx(db), first.id, _said(earlier))
    why = visits.BilledRoad().why_held(db, TENANT, first.visit_id)
    assert "It was not this bill first" in why


# ------------------------------------------- credit note numbers (D-1092)


def _credit(db: Session, number: str, on: date) -> None:  # noqa: F811
    db.add(
        SupplierCredit(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            supplier=VENDOR,
            number=f"SCN-{uuid.uuid4().hex[:8]}",
            supplier_number=number,
            credited_on=on,
            currency_code="NGN",
            liability_account="made-up",
            explanation="made up",
        )
    )
    db.flush()


@pytest.mark.parametrize("yearly", [False, True])
def test_a_credit_number_in_another_year(db, source, yearly: bool) -> None:  # noqa: F811
    if yearly:
        _restarts(db)
    _credit(db, "001", date(2026, 3, 1))
    if not yearly:
        with pytest.raises(ConflictError, match="already on a credit note"):
            _credit(db, "0-01", date(2027, 3, 1))
        return
    _credit(db, "001", date(2027, 3, 1))
    with pytest.raises(ConflictError, match="already on a credit note"):
        _credit(db, "001", date(2027, 9, 1))


def test_two_credit_notes_of_one_number_in_one_save(db, source) -> None:  # noqa: F811
    for number in ("CR-1", "cr 1"):
        db.add(
            SupplierCredit(
                id=uuid.uuid4(),
                tenant_id=TENANT,
                supplier=VENDOR,
                number=f"SCN-{uuid.uuid4().hex[:8]}",
                supplier_number=number,
                credited_on=date(2026, 3, 1),
                currency_code="NGN",
                liability_account="made-up",
                explanation="made up",
            )
        )
    with pytest.raises(ConflictError, match="already on a credit note"):
        db.flush()


def test_the_page_offers_it_was_not_this_bill(db, source) -> None:  # noqa: F811
    """Through the row the list page reads, not straight to the command (D-1148)."""
    earlier = _booked_earlier(db, "INV-F", "20000")
    visits.refresh(db, TENANT)
    first = _rows(db)[0]
    (spec,) = (s for s in payables.lists if s.code == "payables.supplier_visit")
    (press,) = (a for a in spec.actions if a.code == "not_this_bill")

    def offered() -> bool:
        # the row as the page reads it
        ctx = ListContext(
            db,
            TENANT,
            None,
            "made-up",
            AT,
            permissions=frozenset({spec.read}),
            audience=STAFF,
        )
        row = spec.reader.records(ctx, [str(first.id)])[str(first.id)]
        return press.applies(row)

    assert not offered()
    visit_actions.this_booked_bill(_ctx(db), first.id, _said(earlier))
    assert offered()
    visit_actions.not_this_bill(_ctx(db), first.id, {"wrong_because": "other"})
    assert not offered()


@pytest.mark.parametrize("line", [None, 1])
def test_a_visit_goes_on_no_line_of_goods_the_store_keeps(
    db,  # noqa: F811
    source,
    monkeypatch,
    line,
) -> None:
    ordered = uuid.uuid4()
    monkeypatch.setattr(
        visit_actions, "bound_goods", lambda: lambda *a: frozenset({ordered})
    )
    _of_a_project(source)

    with pytest.raises(ActionRefused) as refused:
        _typed(db, source, ("10000", PROJECT, ordered), work_line=line)

    assert refused.value.reason == visit_actions._GOODS_LINE.message_id
