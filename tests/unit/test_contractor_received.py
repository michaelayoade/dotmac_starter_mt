"""A contractor's visits paid by another application: the finance side, the
repairs D-1093 to D-1098, and one walk over both sides. Not run.

Two made-up applications, each with a database of its own: "crm" has the visits,
"fin" pays. The line between them is stood in by `_over` and `_back`, which hand
over exactly what each side publishes.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.command_guard import told
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.idempotency import IdempotencyRecord
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.models import Tenant
from dotmac_kernel.settings_models import DomainSetting
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import (
    contractor_answers,
    contractor_port,
    contractor_work,
    models,
    received,
    visits,
)
from dotmac_payables.models import ContractorAnswerShare, ContractorWorkShare
from dotmac_payables.records import (
    ContractorMoney,
    ContractorReceived,
    ContractorWork,
    SupplierBill,
    SupplierTerms,
    SupplierVisit,
    VisitStanding,
    WorkState,
)
from sqlalchemy import create_engine, event, select, update
from sqlalchemy.orm import Session

from tests.unit.test_payables_supplier_payments import TENANT
from tests.unit.test_visit_billing import AT, DAY, VENDOR, _Source

BY = uuid.uuid4()


def _database() -> Session:
    """One application's own database, made as the payment cases make theirs."""
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_payables": None}},
    )
    DomainSetting.__table__.create(engine)  # the company's zone
    Tenant.__table__.create(engine)
    IdempotencyRecord.__table__.create(engine)
    for name in models.TABLES:
        models.metadata_table(name).create(engine)
    db = Session(engine)
    db.add(Tenant(id=TENANT, slug="alpha", name="Alpha"))
    db.flush()
    return db


class _World:
    def __init__(self, crm: Session, fin: Session) -> None:
        self.crm, self.fin = crm, fin
        self.visits = _Source()
        self.side: Any = None
        #: The sender's restore mark as finance sees it, and finance's own.
        self.their_mark, self.our_mark = "m1", "d1"
        #: When the sender's restore stopped, still waiting for a person.
        self.their_stop: Any = None

    def at_crm(self) -> Session:
        self.side = self.visits
        return self.crm

    def at_fin(self) -> Session:
        self.side = None
        return self.fin


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[_World]:
    crm, fin = _database(), _database()
    two = _World(crm, fin)
    monkeypatch.setattr(
        visits,
        "_asked",
        lambda point: two.side if point == visits.VISIT_SOURCE else None,
    )
    monkeypatch.setattr(visits, "billing_on", lambda db, tenant_id: True)
    monkeypatch.setattr(visits, "_since", lambda db, tenant_id: None)
    monkeypatch.setattr(visits, "company_day", lambda db, tenant_id, now: DAY)
    # the integrator's part: matches and restore marks
    monkeypatch.setattr(
        received, "supplier_of", stand_in(received.supplier_of, lambda *a: (VENDOR, ""))
    )
    monkeypatch.setattr(
        received, "project_of", stand_in(received.project_of, lambda *a: (None, ""))
    )
    monkeypatch.setattr(
        received,
        "_sender",
        stand_in(
            received._sender,
            lambda *a: SimpleNamespace(
                mark=two.their_mark, confirmed_at=None, stopped_at=two.their_stop
            ),
        ),
    )
    monkeypatch.setattr(
        received,
        "_database_mark",
        stand_in(received._database_mark, lambda *a: (two.our_mark, False)),
    )
    for db in (crm, fin):
        db.add(SupplierTerms(id=uuid.uuid4(), tenant_id=TENANT, supplier=VENDOR))
    crm.add(
        ContractorMoney(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            application="fin",
            switched_at=AT - timedelta(days=1),
        )
    )
    crm.flush()
    fin.flush()
    yield two
    for db in (crm, fin):
        db.close()
        db.get_bind().dispose()


def _over(world: _World) -> None:
    """Finance reads the list of lines."""
    shared = world.crm.scalars(select(ContractorWorkShare)).all()
    said = [(str(x.id), contractor_work._said(x)) for x in shared]
    fin = world.at_fin()
    for other_id, record in said:
        received.take(
            fin,
            SimpleNamespace(
                tenant_id=TENANT,
                payload={
                    "id": other_id,
                    "source_application": "crm",
                    "restore": world.their_mark,
                    "record": record,
                },
            ),
        )
    with told(fin, "payables", "payables_services"):
        received.answer(fin, TENANT)


def _back(world: _World) -> None:
    """The sender reads the list of answers."""
    said = []
    for share in world.fin.scalars(select(ContractorAnswerShare)):
        record = {name: getattr(share, name) for name in received._FIELDS}
        record["approved_at"] = received._aware(share.approved_at).isoformat()
        said.append(record)
    crm = world.at_crm()
    for record in said:
        contractor_answers.take_answer(
            crm,
            SimpleNamespace(
                tenant_id=TENANT,
                payload={
                    "source_application": "fin",
                    "restore": "f1",
                    "record": record,
                },
            ),
        )


def _send(world: _World) -> Any:
    visit = world.visits.held[0]
    contractor_work.approved(world.at_crm(), TENANT, visit)
    return visit


def _sent(world: _World) -> ContractorWork:
    return world.crm.scalars(select(ContractorWork)).one()


def _answered(world: _World) -> ContractorAnswerShare:
    return world.fin.scalars(select(ContractorAnswerShare)).one()


def _ask(world: _World, visit: Any, press: str = "send_back") -> None:
    contractor_work.ask_back(world.at_crm(), TENANT, visit.id, press, "Bad", BY, AT)


def _billed_there(world: _World) -> SupplierBill:
    fin = world.at_fin()
    visits.refresh(fin, TENANT)
    (group,) = visits.ready(fin, TENANT)
    return fin.get_one(SupplierBill, visits.draft(fin, TENANT, AT, group))


def _book(world: _World, bill: SupplierBill) -> None:
    # booking is the bill's own command; here only its fact
    world.fin.execute(
        update(SupplierBill).where(SupplierBill.id == bill.id).values(status="booked")
    )
    world.fin.expire_all()


def _ctx(db: Session) -> Any:
    return SimpleNamespace(
        db=db, tenant_id=TENANT, now=AT, actor=SimpleNamespace(id=BY)
    )


# ------------------------------------------------------------------- the walk


def test_approve_bill_book_pay(world, monkeypatch) -> None:
    _send(world)
    _over(world)
    assert _answered(world).state == "taken"
    # nothing was billed, booked or approved by itself
    assert world.fin.scalars(select(SupplierBill)).all() == []
    _back(world)
    assert _sent(world).answer == "taken"

    bill = _billed_there(world)
    _over(world)
    assert (_answered(world).state, _answered(world).bill) == (
        "on_bill",
        bill.number,
    )

    _book(world, bill)
    _over(world)
    _back(world)
    assert (_sent(world).answer, _sent(world).booked_on) == ("booked", bill.number)

    monkeypatch.setattr(received, "_paid", stand_in(received._paid, lambda *a: True))
    _over(world)
    _back(world)
    assert _sent(world).answer == "paid"


def test_the_same_change_twice_changes_nothing(world) -> None:
    _send(world)
    _over(world)
    _back(world)
    written: list[str] = []

    def watch(conn, cursor, statement, *rest) -> None:
        if statement.startswith(("INSERT", "UPDATE", "DELETE")):
            written.append(statement)

    for db in (world.crm, world.fin):
        event.listen(db.get_bind(), "before_cursor_execute", watch)
    _over(world)
    _back(world)

    assert written == []
    assert len(world.fin.scalars(select(ContractorReceived)).all()) == 1
    assert _sent(world).state == WorkState.APPROVED


def test_asked_back_while_only_taken_is_released(world) -> None:
    visit = _send(world)
    _over(world)
    _ask(world, visit)
    _over(world)
    _back(world)

    line = _sent(world)
    assert (line.state, line.answer, line.press_again) == (
        WorkState.ENDED,
        "released",
        True,
    )


def test_asked_back_on_an_untouched_draft_comes_off_it(world) -> None:
    visit = _send(world)
    _over(world)
    _billed_there(world)
    _ask(world, visit)
    _over(world)

    assert _answered(world).state == "released"
    assert [r.bill_id for r in world.fin.scalars(select(SupplierVisit))] == [None]


def test_asked_back_when_booked_is_not_released(world) -> None:
    visit = _send(world)
    _over(world)
    bill = _billed_there(world)
    _book(world, bill)
    _ask(world, visit)
    _over(world)
    _back(world)

    line = world.fin.scalars(select(ContractorReceived)).one()
    assert _answered(world).state == "booked"
    assert f"reverses {bill.number}" in (line.todo or "")
    assert _sent(world).state == WorkState.ASKED_BACK


def test_the_link_down_for_days_releases_nothing(world) -> None:
    visit = _send(world)
    _over(world)
    _ask(world, visit)  # nothing is carried

    assert _sent(world).state == WorkState.ASKED_BACK
    with pytest.raises(ConflictError):
        contractor_work.WorkRoad().release(world.at_crm(), TENANT, visit.id)

    _over(world)
    _back(world)
    assert _sent(world).state == WorkState.ENDED


def test_an_old_release_does_not_end_a_newer_asking(world) -> None:
    visit = _send(world)
    _ask(world, visit)
    _over(world)
    contractor_work.leave(world.at_crm(), TENANT, visit.id)
    _ask(world, visit)

    _back(world)  # the answer to the first asking

    assert _sent(world).state == WorkState.ASKED_BACK


def test_the_switch_turned_back_with_open_lines(world) -> None:
    _send(world)
    _over(world)
    crm = world.at_crm()
    switch = contractor_work.switch(crm, TENANT)
    assert switch is not None
    contractor_work.bring_back(_ctx(crm), switch.id, {})
    assert switch.application == "fin"

    _over(world)
    _back(world)
    contractor_work.bring_back(_ctx(world.at_crm()), switch.id, {})

    assert switch.application is None


def test_after_a_restore_paying_waits_for_a_person(world) -> None:
    _send(world)
    _over(world)
    world.our_mark = "d2"

    fin = world.at_fin()
    assert received.restored(fin, TENANT)
    (found,) = received.received_visits(fin, TENANT)
    assert found.tick


def test_an_unconfirmed_restore_at_the_first_line_asks_to_compare(
    world, monkeypatch
) -> None:
    # D-1157: the backup was from before the first line came
    monkeypatch.setattr(
        received,
        "_database_mark",
        stand_in(received._database_mark, lambda *a: ("d2", True)),
    )
    _send(world)
    _over(world)
    monkeypatch.setattr(
        received,
        "_database_mark",
        stand_in(received._database_mark, lambda *a: ("d2", False)),
    )

    fin = world.at_fin()
    assert received.restored(fin, TENANT)


def test_while_the_senders_restore_waits_every_line_is_ticked(world) -> None:
    _send(world)
    _over(world)
    fin = world.at_fin()
    assert not received.received_visits(fin, TENANT)[0].tick

    world.their_stop = AT

    assert received.received_visits(fin, TENANT)[0].tick


def test_a_visit_the_sender_no_longer_names_is_not_billed(world) -> None:
    _send(world)
    _over(world)
    world.their_mark = "m2"

    fin = world.at_fin()
    assert received.received_visits(fin, TENANT) == []


# ----------------------------------------------------------- D-1093 to D-1098


def test_a_line_finance_still_has_is_not_overwritten(world) -> None:
    visit = _send(world)
    again = replace(visit, approved_at=AT + timedelta(days=1))

    with pytest.raises(ConflictError, match="ask it back first"):
        contractor_work.approved(world.at_crm(), TENANT, again)


def test_a_visit_on_a_bill_here_cannot_be_approved_away(world) -> None:
    visit = world.visits.held[0]
    crm = world.at_crm()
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
        bill_id=uuid.uuid4(),
    )
    crm.add(row)
    crm.flush()  # born waiting, its first standing
    row.standing = VisitStanding.BILLED
    crm.flush()

    with pytest.raises(ConflictError, match="bill here"):
        contractor_work.approved(crm, TENANT, visit)


def test_only_when_ticked_stays_over_a_release(world) -> None:
    visit = _send(world)
    line = _sent(world)
    line.tick_only, line.state = True, WorkState.ENDED
    world.crm.flush()

    again = replace(visit, approved_at=AT + timedelta(days=1))
    contractor_work.approved(world.at_crm(), TENANT, again)

    assert _sent(world).tick_only


def test_a_second_press_of_another_kind_is_refused(world) -> None:
    visit = _send(world)
    _ask(world, visit)

    with pytest.raises(ConflictError, match="waiting for their answer"):
        _ask(world, visit, "take_back_earning")


def test_leave_there_stops_the_return(world) -> None:
    _send(world)
    _over(world)
    crm = world.at_crm()
    switch = contractor_work.switch(crm, TENANT)
    assert switch is not None
    contractor_work.bring_back(_ctx(crm), switch.id, {})
    _over(world)
    _back(world)

    contractor_work.leave_there(_ctx(world.at_crm()), switch.id, {})

    line = _sent(world)
    assert switch.returning_since is None
    assert (line.state, line.asked) == (WorkState.APPROVED, 2)


def test_finance_gone_asks_for_the_comparison_first(world, monkeypatch) -> None:
    _send(world)
    crm = world.at_crm()
    switch = contractor_work.switch(crm, TENANT)
    assert switch is not None
    monkeypatch.setattr(
        contractor_work,
        "_applications",
        stand_in(contractor_work._applications, lambda *a: set()),
    )

    with pytest.raises(ActionRefused):
        contractor_work.finance_gone(_ctx(crm), switch.id, {"why": "Closed"})
    contractor_work.finance_gone(
        _ctx(crm), switch.id, {"why": "Closed", "compared": "on"}
    )

    line = _sent(world)
    assert (line.state, line.tick_only, switch.application) == (
        WorkState.ENDED,
        True,
        None,
    )


def test_finance_gone_leaves_what_it_paid(world, monkeypatch) -> None:
    # D-1155: a paid visit does not come back to be billed again
    _send(world)
    crm = world.at_crm()
    _sent(world).answer = "paid"
    crm.flush()
    switch = contractor_work.switch(crm, TENANT)
    assert switch is not None
    monkeypatch.setattr(
        contractor_work,
        "_applications",
        stand_in(contractor_work._applications, lambda *a: set()),
    )

    contractor_work.finance_gone(
        _ctx(crm), switch.id, {"why": "Closed", "compared": "on"}
    )

    assert _sent(world).state == WorkState.APPROVED
    assert (switch.left_paid, switch.application) == (1, None)
    assert contractor_work.open_in_finance(crm, TENANT, _sent(world).visit_id)


def test_a_bill_paid_in_part_is_said_so(world, monkeypatch) -> None:
    """A3 (D-1480)."""
    _send(world)
    _over(world)
    bill = _billed_there(world)
    _book(world, bill)
    monkeypatch.setattr(received, "_moved", stand_in(received._moved, lambda *a: True))
    monkeypatch.setattr(received, "_paid", stand_in(received._paid, lambda *a: False))
    _over(world)
    _back(world)

    assert (_sent(world).answer, _sent(world).booked_on) == ("part_paid", bill.number)


def test_finance_gone_keeps_a_visit_paid_in_part(world, monkeypatch) -> None:
    """D-1480: ended, it would be billed and paid here whole."""
    _send(world)
    crm = world.at_crm()
    _sent(world).answer = "part_paid"
    _sent(world).booked_on = "BILL-000007"
    crm.flush()
    _gone_for_good(world, monkeypatch)

    line = _sent(world)
    assert (line.state, line.rest_here) == (WorkState.APPROVED, True)
    assert world.at_crm().get_one(ContractorWorkShare, line.id).state == "ended"
    assert line.why == (
        "Bill BILL-000007 there was paid in part: compare with the bank and "
        "enter a bill for the rest under a number of its own"
    )
    switch = contractor_work.switch(world.at_crm(), TENANT)
    assert switch is not None
    assert (switch.left_paid, switch.application) == (1, None)


def test_left_billed_there_takes_the_rest_back(world, monkeypatch) -> None:
    """B3 (D-1490): finance is told it has ended until a person says otherwise."""
    _send(world)
    _sent(world).answer = "part_paid"
    _sent(world).booked_on = "BILL-7"
    world.crm.flush()
    _gone_for_good(world, monkeypatch)
    monkeypatch.setattr(
        contractor_work,
        "_applications",
        stand_in(contractor_work._applications, lambda *a: {"fin"}),
    )

    _leave_there_billed(world)

    line = _sent(world)
    assert (line.state, line.rest_here, line.asked) == (WorkState.APPROVED, False, 1)
    assert world.at_crm().get_one(ContractorWorkShare, line.id).state == "approved"


def test_what_is_paid_in_part_is_not_wiped(world, monkeypatch) -> None:
    """C2: finance restored to before its bill says "released"."""
    _send(world)
    _sent(world).answer = "part_paid"
    _sent(world).booked_on = "BILL-7"
    world.crm.flush()
    _gone_for_good(world, monkeypatch)

    _says(world, "released", "")
    link = SimpleNamespace(source_mark=lambda *a: SimpleNamespace(mark="other"))
    monkeypatch.setattr(contractor_port, "integrator", lambda: link)
    contractor_work._not_seen(world.at_crm(), TENANT)

    line = _sent(world)
    assert (line.state, line.answer, line.booked_on) == (
        WorkState.APPROVED,
        "part_paid",
        "BILL-7",
    )
    assert line.answer_why == "Says released again: compare bank"
    with pytest.raises(ActionRefused):
        _gone_for_good(world, monkeypatch)
    assert _sent(world).state == WorkState.APPROVED


def test_what_finance_holds_is_not_waiting_here(world) -> None:
    visit = _send(world)
    crm = world.at_crm()
    visits.refresh(crm, TENANT)

    held = {r.visit_id for r in crm.scalars(select(SupplierVisit))}
    assert visit.id not in held


def test_a_key_of_another_application_reads_no_line(world) -> None:
    _send(world)
    _over(world)
    stranger = SimpleNamespace(application="shop", tenant_id=TENANT)

    for db, shared, reader in (
        (world.crm, ContractorWorkShare, contractor_work),
        (world.fin, ContractorAnswerShare, received),
    ):
        mine = db.scalars(select(shared).where(reader._rows_for(db, stranger)))
        assert mine.all() == []


# ------------------------------------------------------- after "Finance is gone"


def _gone_for_good(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The link goes off and the head of finance here ends what it has."""
    crm = world.at_crm()
    switch = contractor_work.switch(crm, TENANT)
    assert switch is not None
    monkeypatch.setattr(
        contractor_work,
        "_applications",
        stand_in(contractor_work._applications, lambda *a: set()),
    )
    contractor_work.finance_gone(
        _ctx(crm), switch.id, {"why": "Closed", "compared": "on"}
    )


def _says(world: _World, state: str, bill: str) -> None:
    """One answer of finance, as it publishes it."""
    line = _sent(world)
    record = {
        "work": str(line.id),
        "number": line.number,
        "approved_at": received._aware(line.approved_at).isoformat(),
        "request": line.asked,
        "state": state,
        "why": None,
        "bill": bill,
        "reversed_bill": None,
    }
    contractor_answers.take_answer(
        world.at_crm(),
        SimpleNamespace(
            tenant_id=TENANT,
            payload={"source_application": "fin", "restore": "f1", "record": record},
        ),
    )


def _on_our_draft(world: _World, visit: Any) -> SupplierBill:
    """The visit ticked onto a bill of ours."""
    crm = world.at_crm()
    bill = SupplierBill(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        supplier=VENDOR,
        number="OUR-1",
        supplier_number="INV-1",
        billed_on=AT.date(),
        received_on=AT.date(),
        currency_code="NGN",
        status="draft",
    )
    crm.add(bill)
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
        bill_id=bill.id,
    )
    crm.add(row)
    crm.flush()  # born waiting, its first standing
    row.standing = VisitStanding.BILLED
    crm.flush()
    return bill


def test_paid_after_it_ended_here_is_never_offered_again(world, monkeypatch) -> None:
    # D-1214
    visit = _send(world)
    _gone_for_good(world, monkeypatch)
    assert _sent(world).state == WorkState.ENDED

    _says(world, "paid", "BILL-77")

    line = _sent(world)
    assert (line.state, line.answer, line.booked_on, line.tick_only) == (
        WorkState.APPROVED,
        "paid",
        "BILL-77",
        True,
    )
    crm = world.at_crm()
    assert crm.get_one(ContractorWorkShare, line.id).state == "approved"
    visits.refresh(crm, TENANT)
    assert visit.id not in {r.visit_id for r in crm.scalars(select(SupplierVisit))}


def test_paid_after_we_billed_it_here_the_line_stays_ended(world, monkeypatch) -> None:
    # D-1214: our own bill's payment is held instead (kept press cases)
    visit = _send(world)
    _gone_for_good(world, monkeypatch)
    _on_our_draft(world, visit)

    _says(world, "paid", "BILL-77")

    line = _sent(world)
    assert (line.state, line.answer) == (WorkState.ENDED, "paid")


@pytest.mark.parametrize("drafted", [False, True], ids=["ended", "on our bill"])
def test_paid_in_part_there_is_heard_as_paid(world, monkeypatch, drafted) -> None:
    """B2 (D-1480)."""
    visit = _send(world)
    _gone_for_good(world, monkeypatch)
    if drafted:
        _on_our_draft(world, visit)

    _says(world, "part_paid", "BILL-77")

    line = _sent(world)
    stands = WorkState.ENDED if drafted else WorkState.APPROVED
    assert (line.state, line.answer) == (stands, "part_paid")
    if drafted:
        bills = [world.crm.scalars(select(SupplierBill)).one().id]
        assert "in part" in received._paid_there(world.at_crm(), TENANT, bills)


def test_left_billed_there_finance_may_pay_it(world, monkeypatch) -> None:
    # D-1214, D-1215: one walk over both applications' books
    _send(world)
    _over(world)
    bill = _billed_there(world)
    _book(world, bill)
    _gone_for_good(world, monkeypatch)  # the link is off; we never billed it
    _over(world)

    held = world.fin.scalars(select(ContractorReceived)).one()
    assert held.state == WorkState.ENDED
    assert "Leave it billed there" in (held.todo or "")

    monkeypatch.setattr(
        contractor_work,
        "_applications",
        stand_in(contractor_work._applications, lambda *a: {"fin"}),
    )
    _back(world)  # the link comes back: "on a booked bill"
    line = _sent(world)
    pressed = contractor_work.LEAVE_BILLED_THERE
    assert line.state == WorkState.ENDED
    applies = pressed.spec["applies_to"]
    assert applies({"state": line.state, "answer": line.answer})

    contractor_work.leave_billed_there(
        _ctx(world.at_crm()), line.id, {"not_billed": "on", "because": "Never billed"}
    )
    _over(world)

    line = _sent(world)
    held = world.fin.scalars(select(ContractorReceived)).one()
    assert (line.state, line.asked) == (WorkState.APPROVED, 1)
    assert (held.state, held.todo) == (WorkState.APPROVED, None)
    assert _answered(world).state == "booked"  # nothing was paid by the press


def _held_there(world: _World, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Ended here by "Finance is gone", then finance says it is booked there."""
    visit = _send(world)
    _gone_for_good(world, monkeypatch)
    monkeypatch.setattr(
        contractor_work,
        "_applications",
        stand_in(contractor_work._applications, lambda *a: {"fin"}),
    )
    _says(world, "booked", "BILL-77")
    return visit


def _leave_there_billed(world: _World) -> None:
    contractor_work.leave_billed_there(
        _ctx(world.at_crm()),
        _sent(world).id,
        {"not_billed": "on", "because": "Never billed"},
    )


def test_a_visit_drafted_here_meanwhile_refuses_the_press(world, monkeypatch) -> None:
    visit = _held_there(world, monkeypatch)
    _on_our_draft(world, visit)

    with refused_saying("bill OUR-1 here"):
        _leave_there_billed(world)
    assert _sent(world).state == WorkState.ENDED


def test_an_amount_no_longer_approved_refuses_the_press(world, monkeypatch) -> None:
    visit = _held_there(world, monkeypatch)
    world.visits.held.remove(visit)

    with refused_saying("not approved any more"):
        _leave_there_billed(world)


def test_paid_there_after_the_approval_went_may_be_left_approved(world) -> None:
    # D-1266: the job asked it back, finance had booked and paid it first
    visit = _send(world)
    _over(world)
    contractor_work.ask_back(
        world.at_crm(), TENANT, visit.id, "", "Not approved any more", None, AT
    )
    world.visits.held.remove(visit)
    _says(world, "paid", "BILL-77")

    contractor_work.leave(world.at_crm(), TENANT, visit.id)

    line = _sent(world)
    assert (line.state, line.answer, line.booked_on) == (
        WorkState.APPROVED,
        "paid",
        "BILL-77",
    )


def test_finance_gone_is_not_pressed_again_over_a_paid_line(world, monkeypatch) -> None:
    # D-1216: the paid line keeps the old name for ever
    _send(world)
    _sent(world).answer = "paid"
    world.crm.flush()
    _gone_for_good(world, monkeypatch)

    with pytest.raises(ActionRefused):
        _gone_for_good(world, monkeypatch)


def test_a_restore_without_a_mark_file_still_asks_to_compare(
    world, monkeypatch
) -> None:
    # D-1218: no mark before and none after
    monkeypatch.setattr(
        received,
        "_database_mark",
        stand_in(received._database_mark, lambda *a: ("", True)),
    )
    _send(world)
    _over(world)
    monkeypatch.setattr(
        received,
        "_database_mark",
        stand_in(received._database_mark, lambda *a: ("", False)),
    )

    assert received.restored(world.at_fin(), TENANT)
