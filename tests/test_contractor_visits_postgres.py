"""Two sessions at once on contractors' visits between applications (the
condition for switching on). Not run."""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import contractor_answers, contractor_work, visits
from dotmac_payables.records import (
    ContractorMoney,
    ContractorWork,
    SupplierTerms,
    SupplierVisit,
    VisitStanding,
    WorkState,
)
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from tests.test_accounting_payables_isolation import (
    _superuser_url,
    _url_for,
    migrated_finance,  # noqa: F401
)

AT = datetime(2026, 12, 2, tzinfo=UTC)


def _seeded(migrated_finance) -> tuple[Any, uuid.UUID, Any]:  # noqa: F811
    engine = create_engine(
        _url_for(_superuser_url(), migrated_finance[0].rsplit("/", 1)[1]),
        connect_args={"options": "-c session_replication_role=replica"},
    )
    tenant, supplier = uuid.uuid4(), uuid.uuid4()
    visit = SimpleNamespace(
        id=uuid.uuid4(),
        number="WO-1",
        day=date(2026, 12, 1),
        amount=Decimal(100),
        currency="NGN",
        approved_at=AT,
        payee_id=supplier,
        installer_id=uuid.uuid4(),
        own_staff=False,
        project_id=None,
    )
    with Session(engine) as db:
        db.execute(
            text("INSERT INTO public.tenants (id, slug, name) VALUES (:t, :s, 'T')"),
            {"t": tenant, "s": f"tb-{tenant.hex[:8]}"},
        )
        db.add(SupplierTerms(id=uuid.uuid4(), tenant_id=tenant, supplier=supplier))
        db.add(
            ContractorMoney(
                id=uuid.uuid4(),
                tenant_id=tenant,
                application="fin",
                switched_at=datetime(2026, 12, 1, tzinfo=UTC),
            )
        )
        db.commit()
    return engine, tenant, visit


def _waits(engine: Any, first: Any, second: Any) -> None:
    """``first`` holds; ``second`` must wait for its save."""
    with Session(engine) as holding:
        first(holding)

        def run() -> None:
            with Session(engine) as db:
                second(db)
                db.commit()

        other = threading.Thread(target=run)
        other.start()
        other.join(1)
        assert other.is_alive(), "did not wait"
        holding.commit()
    other.join(10)
    assert not other.is_alive()


def test_the_job_waits_while_an_approval_is_taken_back(
    migrated_finance,  # noqa: F811
    monkeypatch,
) -> None:
    engine, tenant, visit = _seeded(migrated_finance)
    standing = [visit]
    source = SimpleNamespace(approved=lambda *a: list(standing))
    monkeypatch.setattr(
        visits,
        "_asked",
        lambda point: source if point == visits.VISIT_SOURCE else None,
    )

    def take_back(db: Session) -> None:
        contractor_work.WorkRoad().release(db, tenant, visit.id)
        standing.clear()  # what the other press saves

    _waits(engine, take_back, lambda db: contractor_work.catch_up(db, tenant))

    with Session(engine) as db:
        rows = db.scalars(
            select(ContractorWork).where(ContractorWork.tenant_id == tenant)
        ).all()
    assert rows == []
    engine.dispose()


def test_a_release_that_arrives_while_it_is_left_approved_ends_nothing(
    migrated_finance,  # noqa: F811
    monkeypatch,
) -> None:
    engine, tenant, visit = _seeded(migrated_finance)
    # "Leave it approved" asks whether the amount still stands approved
    source = SimpleNamespace(approved=lambda *a: [visit])
    monkeypatch.setattr(
        visits,
        "_asked",
        lambda point: source if point == visits.VISIT_SOURCE else None,
    )
    with Session(engine) as db:
        contractor_work.approved(db, tenant, visit)
        contractor_work.ask_back(db, tenant, visit.id, "send_back", "Bad", None, AT)
        db.commit()
        line = contractor_work.line(db, tenant, visit.id)
        assert line is not None
        record = SimpleNamespace(
            tenant_id=tenant,
            payload={
                "source_application": "fin",
                "restore": "f1",
                "record": {
                    "work": str(line.id),
                    "number": "WO-1",
                    "approved_at": AT.isoformat(),
                    "request": line.asked,
                    "state": "released",
                    "why": None,
                    "bill": None,
                    "reversed_bill": None,
                },
            },
        )

    _waits(
        engine,
        lambda db: contractor_work.leave(db, tenant, visit.id),
        lambda db: contractor_answers.take_answer(db, record),
    )

    with Session(engine) as db:
        line = contractor_work.line(db, tenant, visit.id)
        assert line is not None and line.state == WorkState.APPROVED
    engine.dispose()


def test_a_draft_waits_while_it_is_left_billed_there_and_is_refused(
    migrated_finance,  # noqa: F811
    monkeypatch,
) -> None:
    engine, tenant, visit = _seeded(migrated_finance)
    source = SimpleNamespace(approved=lambda *a: [visit])
    monkeypatch.setattr(
        visits,
        "_asked",
        lambda point: source if point == visits.VISIT_SOURCE else None,
    )
    monkeypatch.setattr(
        contractor_work,
        "_applications",
        stand_in(contractor_work._applications, lambda *a: {"fin"}),
    )
    with Session(engine) as db:
        contractor_work.approved(db, tenant, visit)
        line = contractor_work.line(db, tenant, visit.id)
        assert line is not None
        line.state, line.answer, line.booked_on = WorkState.ENDED, "booked", "B-77"
        ident = line.id
        db.add(
            SupplierVisit(
                id=uuid.uuid4(),
                tenant_id=tenant,
                visit_id=visit.id,
                visit_number=visit.number,
                installer=visit.installer_id,
                supplier=visit.payee_id,
                visit_day=visit.day,
                approved_at=AT,
                currency_code="NGN",
                approved=visit.amount,
                standing=VisitStanding.WAITING,
            )
        )
        db.commit()
    refused: list[Exception] = []

    def press(db: Session) -> None:
        ctx = SimpleNamespace(
            db=db, tenant_id=tenant, now=AT, actor=SimpleNamespace(id=uuid.uuid4())
        )
        contractor_work.leave_billed_there(
            ctx, ident, {"not_billed": "on", "because": "Never billed"}
        )

    def draft(db: Session) -> None:
        row = db.scalars(
            select(SupplierVisit)
            .where(SupplierVisit.tenant_id == tenant)
            .with_for_update()
        ).one()
        row.bill_id = uuid.uuid4()
        try:
            db.flush()
        except ConflictError as error:
            refused.append(error)
            db.rollback()

    _waits(engine, press, draft)

    assert len(refused) == 1
    engine.dispose()
