"""The press kept while finance had the visit, finished by the job; a press that
only asks; matching by real offers and project links; a restore and a payment.
Written new, not run.
"""

# ruff: noqa: F811 (the imported fixtures are asked for by name)

from __future__ import annotations

import importlib
import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_integration.mapping import RecordLink
from dotmac_kernel import commands, record_actions
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import PartyType
from dotmac_kernel.settings_models import DomainSetting
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import (
    contractor_feed,
    contractor_port,
    contractor_work,
    received,
    visits,
)
from dotmac_payables.records import (
    AfterRelease,
    ContractorMoney,
    ContractorReceived,
    ContractorWork,
    OfferStanding,
    SupplierBill,
    SupplierOffer,
    SupplierTerms,
    SupplierVisit,
    VisitStanding,
    WorkState,
)
from dotmac_work_orders import jobs, wiring
from dotmac_work_orders.lifecycle import Status
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

from tests.unit import test_payables_supplier_payments as payments
from tests.unit.test_contractor_received import (  # noqa: F401
    _ask,
    _back,
    _over,
    _send,
    _sent,
    world,
)
from tests.unit.test_payables_supplier_payments import TENANT, db  # noqa: F401
from tests.unit.test_visit_billing import AT, VENDOR

_SUPPLIER_OF = received.supplier_of
_PROJECT_OF = received.project_of
NOW = datetime(2026, 12, 9, tzinfo=UTC)
# the module, not the function of the same name
person_now = importlib.import_module("dotmac_kernel.person_now")


# ------------------------------------------------- nothing follows an asked press


@pytest.mark.parametrize(
    "code", ["send_back", "send_back_to_planner", "take_back_earning"]
)
def test_a_press_that_only_asks_is_not_done(monkeypatch, code) -> None:
    asked: list[str] = []
    monkeypatch.setattr(wiring, "asked_command", lambda *a: None)
    monkeypatch.setattr(wiring, "sent_elsewhere", lambda *a: True)
    monkeypatch.setattr(wiring, "why_not", lambda *a: None)
    monkeypatch.setattr(wiring, "_ask_back_now", lambda *a: asked.append(a[2]))
    monkeypatch.setattr(
        wiring, "run_command", lambda *a: pytest.fail("the visit was changed")
    )
    row = SimpleNamespace(status="completed")
    ctx: Any = SimpleNamespace(
        db=SimpleNamespace(get=lambda *a, **k: row),
        tenant_id=TENANT,
        now=NOW,
        actor=SimpleNamespace(id=uuid.uuid4()),
    )

    answer = record_actions._OWN[(WorkOrder, code)].run(
        ctx, uuid.uuid4(), key=None, reason="Bad", day=None, values={}
    )

    # what follows a press follows only a done one
    assert answer.outcome != commands.DONE
    assert asked == [code]


# --------------------------------------------------------------- the kept press


def _released(world) -> Any:
    visit = _send(world)
    _over(world)
    _ask(world, visit)
    _over(world)
    _back(world)
    return visit


def test_a_released_press_waits_for_the_job(world) -> None:
    visit = _released(world)
    road = contractor_work.WorkRoad()

    (kept,) = road.to_finish(world.at_crm(), TENANT, NOW, 8)

    assert (kept.visit_id, kept.press, kept.why) == (visit.id, "send_back", "Bad")


def test_tries_wait_longer_and_then_stop_with_the_reason(world) -> None:
    visit = _released(world)
    road = contractor_work.WorkRoad()
    crm = world.at_crm()
    waits = []
    for _ in range(2):
        road.finishing_failed(crm, TENANT, visit.id, "No", NOW, 3, False)
        line = _sent(world)
        waits.append(contractor_work._aware(line.press_after) - NOW)
        assert road.to_finish(crm, TENANT, NOW, 3) == []
        assert line.after_release == AfterRelease.BEING_FINISHED
    road.finishing_failed(crm, TENANT, visit.id, "No", NOW, 3, False)

    line = _sent(world)
    assert waits == [timedelta(minutes=5), timedelta(minutes=10)]
    assert (line.press_tries, line.press_after, line.press_failed) == (3, None, "No")
    assert line.press_again
    assert line.after_release == AfterRelease.NOT_FINISHED
    assert road.to_finish(crm, TENANT, NOW + timedelta(days=30), 3) == []
    # a higher limit takes it up again
    assert road.to_finish(crm, TENANT, NOW, 4)
    road.finished(crm, TENANT, visit.id)
    assert _sent(world).after_release is None


#: What the line still holds when the job has the visit.
_STILL_KEPT: list[Any] = []


def _stood_in(monkeypatch, row: Any, *, may: bool = True) -> list[Any]:
    done: list[Any] = []
    monkeypatch.setattr(jobs, "presses_to_finish", lambda *a: list(_STILL_KEPT))
    monkeypatch.setattr(jobs, "_may", lambda *a: may)
    monkeypatch.setattr(jobs, "asked_command", lambda ctx, model, code, _: code)
    monkeypatch.setattr(
        jobs, "run_command", lambda ctx, command, *a: done.append(command)
    )
    monkeypatch.setattr(jobs, "press_done", lambda *a: done.append("closed"))
    monkeypatch.setattr(
        jobs, "press_failed", lambda *a: done.append(("failed", a[3], a[6]))
    )
    monkeypatch.setattr(jobs, "ListContext", lambda *a, **k: None)
    return done


def _visit(**changes: Any) -> Any:
    held: dict[str, Any] = {
        "id": uuid.uuid4(),
        "tenant_id": TENANT,
        "status": Status.COMPLETED.value,
        "earning_approved_at": AT,
        "completed_at": AT,
    }
    return SimpleNamespace(**{**held, **changes})


def _kept(row: Any, press: str = "send_back") -> Any:
    return contractor_work.KeptPress(row.id, press, "Bad", uuid.uuid4(), NOW, AT, 1)


def _finish(row: Any, press: str = "send_back") -> str:
    db: Any = SimpleNamespace(get=lambda *a, **k: row)
    kept = _kept(row, press)
    _STILL_KEPT[:] = [kept]
    return jobs._finish(db, TENANT, kept, NOW, 8)


@pytest.mark.parametrize(
    "press", ["send_back", "send_back_to_planner", "take_back_earning"]
)
def test_the_job_repeats_exactly_what_was_pressed(monkeypatch, press) -> None:
    row = _visit()
    done = _stood_in(monkeypatch, row)

    assert _finish(row, press) == "done"
    assert done == [f"finish_{press}", "closed"]


def test_what_is_done_already_is_only_closed(monkeypatch) -> None:
    row = _visit(status="paused", earning_approved_at=None)
    done = _stood_in(monkeypatch, row)

    assert _finish(row) == "gone"
    assert done == ["closed"]


@pytest.mark.parametrize(
    "changes",
    [
        {"earning_approved_at": NOW + timedelta(days=1)},
        {"completed_at": NOW + timedelta(days=1)},
    ],
)
def test_finished_or_approved_again_is_left_to_a_person(monkeypatch, changes) -> None:
    row = _visit(**changes)
    done = _stood_in(monkeypatch, row)

    _finish(row)

    assert done == [("failed", jobs._APPROVED_AGAIN, True)]


def test_a_person_whose_access_is_on_hold_may_not(monkeypatch) -> None:
    # D-1173: the roles are still there, the answer is nobody
    party = SimpleNamespace(
        tenant_id=TENANT, party_type=PartyType.person, is_active=True
    )
    monkeypatch.setattr(person_now.access_holds, "current", lambda *a: object())
    monkeypatch.setattr(
        person_now.role_rights,
        "held_codes",
        lambda *a: pytest.fail("rights were read under a hold"),
    )
    db: Any = SimpleNamespace(get=lambda *a, **k: party)

    assert not jobs._may(db, TENANT, uuid.uuid4(), "any.right")


def test_without_the_persons_right_nothing_is_done(monkeypatch) -> None:
    row = _visit()
    done = _stood_in(monkeypatch, row, may=False)

    _finish(row)

    assert done == [("failed", jobs._NO_RIGHT, False)]


def test_leave_it_approved_pressed_meanwhile_stands(monkeypatch) -> None:
    # D-1174: the job made its list, then the line was let be
    row = _visit()
    done = _stood_in(monkeypatch, row)
    _STILL_KEPT.clear()
    db: Any = SimpleNamespace(get=lambda *a, **k: row)

    assert jobs._finish(db, TENANT, _kept(row), NOW, 8) == "gone"
    assert done == []


def test_one_unforeseen_failure_does_not_stop_the_others(monkeypatch) -> None:
    # D-1190
    first, second = _kept(_visit()), _kept(_visit())
    failed: list[tuple[Any, str]] = []
    monkeypatch.setattr(jobs, "resolve_value", lambda *a, **k: 8)
    monkeypatch.setattr(jobs, "presses_to_finish", lambda *a: [first, second])

    def finish(db, tenant_id, kept, now, limit) -> str:
        if kept == first:
            raise ValueError("a record's words")
        return "done"

    monkeypatch.setattr(jobs, "_finish", finish)
    monkeypatch.setattr(jobs, "press_failed", lambda *a: failed.append((a[2], a[3])))
    sessions: Any = SimpleNamespace(transaction=lambda: nullcontext())

    outcome = jobs.kept_presses(sessions, None, SimpleNamespace(tenant_id=TENANT))

    assert outcome.counters == {"finished": 1, "not_finished": 1}
    assert failed == [(first.visit_id, "It could not be done (ValueError)")]


def test_a_large_number_of_tries_waits_a_day_at_most(world) -> None:
    visit = _released(world)
    road = contractor_work.WorkRoad()
    crm = world.at_crm()
    line = _sent(world)
    line.press_tries = 60
    crm.flush()

    road.finishing_failed(crm, TENANT, visit.id, "No", NOW, 100, False)

    assert contractor_work._aware(_sent(world).press_after) - NOW == timedelta(days=1)


# ------------------------------------------- real offers and real project links


@pytest.fixture
def matches(monkeypatch) -> Any:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {
                "mod_payables": None,
                RecordLink.__table__.schema: None,
            }
        },
    )
    DomainSetting.__table__.create(engine)  # the company's zone
    for table in (
        SupplierOffer.__table__,
        SupplierTerms.__table__,
        RecordLink.__table__,
    ):
        table.create(engine)
    connections = [uuid.uuid4(), uuid.uuid4()]
    monkeypatch.setattr(
        received, "_theirs", stand_in(received._theirs, lambda *a: connections)
    )
    # real project links are asked through the link, as an app composes it
    monkeypatch.setattr(contractor_port, "_INTEGRATOR", [contractor_feed.INTEGRATOR])
    with Session(engine) as session:
        yield session, connections
    engine.dispose()


def _offer(db, connection, supplier) -> None:
    offer = SupplierOffer(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        installation_id=connection,
        other_id="c1",
        name="A company",
        supplier=supplier,
    )
    db.add(offer)
    db.flush()  # born waiting; matching it is a move
    offer.standing = OfferStanding.ACCEPTED
    db.flush()


def test_the_supplier_is_the_one_every_connection_says(matches, monkeypatch) -> None:
    db, (first, second) = matches
    monkeypatch.setattr(
        visits, "_is_supplier", stand_in(visits._is_supplier, lambda *a: True)
    )
    assert _SUPPLIER_OF(db, TENANT, "crm", "c1") == (None, "contractor_not_accepted")
    _offer(db, first, VENDOR)
    assert _SUPPLIER_OF(db, TENANT, "crm", "c1") == (VENDOR, "")

    _offer(db, second, uuid.uuid4())

    assert _SUPPLIER_OF(db, TENANT, "crm", "c1") == (None, "contractor_matched_twice")


def _link(db, connection, ours, ended=None) -> None:
    db.add(
        RecordLink(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            installation_id=connection,
            kind="project",
            own_id=str(ours),
            other_id="p1",
            linked_at=NOW,
            ended_at=ended,
        )
    )
    db.flush()


def test_the_project_is_the_one_link_still_standing(matches) -> None:
    db, (first, second) = matches
    ours = uuid.uuid4()
    _link(db, first, uuid.uuid4(), ended=NOW)
    assert _PROJECT_OF(db, TENANT, "crm", "p1") == (None, "project_not_here")
    _link(db, first, ours)
    assert _PROJECT_OF(db, TENANT, "crm", "p1") == (ours, "")

    _link(db, second, uuid.uuid4())

    assert _PROJECT_OF(db, TENANT, "crm", "p1") == (None, "project_matched_twice")


# ------------------------------------------------------- a restore and a payment


def _paying(db, monkeypatch, *, sent_here: bool = True) -> Any:
    """A booked bill with a received visit, and a draft payment of it."""
    bill = uuid.uuid4()
    line = uuid.uuid4()
    owed = payments._obligation(db, amount="1000")
    db.execute(
        update(payments.models.SupplierInvoice)
        .where(payments.models.SupplierInvoice.id == owed.invoice_id)
        .values(procurement_ref=f"supplier_bill:{bill}")
    )
    db.add(
        SupplierBill(
            id=bill,
            tenant_id=TENANT,
            supplier=VENDOR,
            supplier_number="INV-9",
            billed_on=AT.date(),
            received_on=AT.date(),
            currency_code="NGN",
            status="booked",
        )
    )
    row = SupplierVisit(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        visit_id=line,
        visit_number="WO-1",
        application="crm" if sent_here else None,
        supplier=VENDOR,
        visit_day=AT.date(),
        approved_at=AT,
        currency_code="NGN",
        approved=1000,
        standing=VisitStanding.WAITING,
        bill_id=bill,
    )
    db.add(row)
    db.flush()  # born waiting, its first standing
    row.standing = VisitStanding.BILLED
    if sent_here:
        db.add(
            ContractorReceived(
                id=line,
                tenant_id=TENANT,
                application="crm",
                other_id="w1",
                number="WO-1",
                visit_day=AT.date(),
                contractor="c1",
                currency_code="NGN",
                net=1000,
                approved_at=AT,
                known_at=AT,
                state=WorkState.APPROVED,
                request=0,
                tick_only=False,
                mark="m1",
            )
        )
        db.add(ContractorMoney(id=uuid.uuid4(), tenant_id=TENANT, bank_mark="d1"))
    db.flush()
    monkeypatch.setattr(
        received, "supplier_of", stand_in(received.supplier_of, lambda *a: (VENDOR, ""))
    )
    return payments._create(db, payments._command([(owed, "1000")]))


def test_after_a_restore_no_payment_of_these_visits_is_approved(
    db,
    monkeypatch,
) -> None:
    payment = _paying(db, monkeypatch)
    monkeypatch.setattr(
        received,
        "_database_mark",
        stand_in(received._database_mark, lambda *a: ("d2", False)),
    )

    with pytest.raises(ConflictError, match="restored"):
        payments._approve(db, payment)


def test_a_payment_of_a_visit_matched_otherwise_is_not_approved(
    db,
    monkeypatch,
) -> None:
    payment = _paying(db, monkeypatch)
    monkeypatch.setattr(
        received,
        "_database_mark",
        stand_in(received._database_mark, lambda *a: ("d1", False)),
    )
    monkeypatch.setattr(
        received,
        "supplier_of",
        stand_in(received.supplier_of, lambda *a: (uuid.uuid4(), "")),
    )

    with pytest.raises(ConflictError, match="another company"):
        payments._approve(db, payment)


def test_a_payment_of_a_visit_the_sender_ended_is_not_approved(
    db,
    monkeypatch,
) -> None:
    # D-1155: ended there while still on a booked bill here
    payment = _paying(db, monkeypatch)
    monkeypatch.setattr(
        received,
        "_database_mark",
        stand_in(received._database_mark, lambda *a: ("d1", False)),
    )
    db.execute(update(ContractorReceived).values(state=WorkState.ENDED))
    db.expire_all()

    with pytest.raises(ConflictError, match="ended visit WO-1 on bill"):
        payments._approve(db, payment)


def test_our_bill_of_a_visit_finance_says_it_paid_is_not_paid(
    db,
    monkeypatch,
) -> None:
    # D-1214: our own visit, ticked onto our bill after "Finance is gone"
    payment = _paying(db, monkeypatch, sent_here=False)
    db.add(
        line := ContractorWork(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            visit_id=db.scalars(select(SupplierVisit.visit_id)).one(),
            number="WO-1",
            application="fin",
            supplier=VENDOR,
            terms_id=uuid.uuid4(),
            visit_day=AT.date(),
            currency_code="NGN",
            net=1000,
            approved_at=AT,
            asked=0,
            answer="paid",
            booked_on="BILL-77",
        )
    )
    db.flush()
    # born approved, and ended by a declared move: a line is never born ended
    line.state = WorkState.ENDED
    db.flush()

    with pytest.raises(ConflictError, match="says it paid visit WO-1 on bill BILL-77"):
        payments._approve(db, payment)


def test_our_bill_of_a_visit_approved_anew_after_it_was_paid_is_not_paid(
    db,
    monkeypatch,
) -> None:
    # D-1267: finance paid the older approval; ours is billed on the newer one
    payment = _paying(db, monkeypatch, sent_here=False)
    db.add(
        line := ContractorWork(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            visit_id=db.scalars(select(SupplierVisit.visit_id)).one(),
            number="WO-1",
            application="fin",
            supplier=VENDOR,
            terms_id=uuid.uuid4(),
            visit_day=AT.date(),
            currency_code="NGN",
            net=1000,
            approved_at=AT - timedelta(days=2),
            asked=0,
            answer="paid",
            booked_on="BILL-77",
        )
    )
    db.flush()
    # born approved, and ended by a declared move: a line is never born ended
    line.state = WorkState.ENDED
    db.flush()

    with pytest.raises(ConflictError, match="says it paid visit WO-1 on bill BILL-77"):
        payments._approve(db, payment)
