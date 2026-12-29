"""Two presses at once: a contractor's visit (D-1041), a number (D-1047).
Not run."""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from dotmac_kernel.exceptions import ConflictError
from dotmac_payables import visits
from dotmac_payables.records import (
    SupplierBill,
    SupplierTerms,
    SupplierVisit,
    VisitStanding,
)
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from tests.test_accounting_payables_isolation import (
    _superuser_url,
    _url_for,
    migrated_finance,  # noqa: F401
)


def test_taking_the_approval_back_waits_for_a_booking(
    migrated_finance,  # noqa: F811
) -> None:
    # seeding skips triggers and keys, which only the superuser may do
    engine = create_engine(
        _url_for(_superuser_url(), migrated_finance[0].rsplit("/", 1)[1]),
        connect_args={"options": "-c session_replication_role=replica"},
    )
    tenant, bill_id, visit_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    day = date(2026, 12, 1)
    with Session(engine) as db:
        db.execute(
            text("INSERT INTO public.tenants (id, slug, name) VALUES (:t, :s, 'T')"),
            {"t": tenant, "s": f"tb-{tenant.hex[:8]}"},
        )
        db.add(
            SupplierBill(
                id=bill_id,
                tenant_id=tenant,
                supplier=uuid.uuid4(),
                supplier_number="TWO-1",
                billed_on=day,
                received_on=day,
                currency_code="NGN",
                status="waiting",
            )
        )
        row = SupplierVisit(
            id=uuid.uuid4(),
            tenant_id=tenant,
            visit_id=visit_id,
            visit_number="WO-1",
            installer=uuid.uuid4(),
            visit_day=day,
            approved_at=datetime(2026, 12, 2, tzinfo=UTC),
            approved=Decimal(100),
            currency_code="NGN",
            standing=VisitStanding.WAITING,
            by_hand=False,
            bill_id=bill_id,
        )
        db.add(row)
        db.flush()  # born waiting, its first standing
        row.standing = VisitStanding.DRAFTED
        db.commit()
    seen: list[bool] = []

    def take_back() -> None:
        with Session(engine) as db:
            seen.append(visits.BilledRoad().stands(db, tenant, visit_id))
            db.commit()

    with Session(engine) as booking:
        bill = booking.get(SupplierBill, bill_id, with_for_update=True)
        assert bill is not None
        bill.status = "booked"
        booking.flush()
        other = threading.Thread(target=take_back)
        other.start()
        other.join(1)
        assert other.is_alive(), "read the bill without waiting for it"
        booking.commit()
    other.join(10)
    assert seen == [True]
    engine.dispose()


def test_one_number_of_one_year_saved_twice_at_once(
    migrated_finance,  # noqa: F811
) -> None:
    engine = create_engine(
        _url_for(_superuser_url(), migrated_finance[0].rsplit("/", 1)[1]),
        connect_args={"options": "-c session_replication_role=replica"},
    )
    tenant, supplier = uuid.uuid4(), uuid.uuid4()
    with Session(engine) as db:
        db.execute(
            text("INSERT INTO public.tenants (id, slug, name) VALUES (:t, :s, 'T')"),
            {"t": tenant, "s": f"tb-{tenant.hex[:8]}"},
        )
        db.add(
            SupplierTerms(
                id=uuid.uuid4(),
                tenant_id=tenant,
                supplier=supplier,
                number_restarts_yearly=True,
            )
        )
        db.commit()

    def bill() -> SupplierBill:
        return SupplierBill(
            id=uuid.uuid4(),
            tenant_id=tenant,
            supplier=supplier,
            supplier_number="001",
            billed_on=date(2027, 1, 5),
            received_on=date(2027, 1, 5),
            currency_code="NGN",
        )

    refused: list[str] = []

    def second() -> None:
        with Session(engine) as db:
            db.add(bill())
            try:
                db.commit()
            except ConflictError as exc:
                refused.append(str(exc))

    with Session(engine) as first:
        first.add(bill())
        first.flush()
        other = threading.Thread(target=second)
        other.start()
        other.join(1)
        assert other.is_alive(), "saved without waiting for the number"
        first.commit()
    other.join(10)
    assert len(refused) == 1 and "already on a bill" in refused[0]
    engine.dispose()
