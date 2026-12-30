"""Sub's invoices of a day reach ERP as one total and are booked once, also
when the same record is read twice. Sub is a stand-in: the record as the
integrator hands it to the flow. The read over the wire is in
test_totals_pulled; the real pair is for phase 13.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import dotmac_durable_timers
import pytest
from dotmac_accounting import control_figures
from dotmac_accounting.models import FiscalPeriod, RefusedBooking
from dotmac_accounting.totals_flow import TotalArgs, book_total, queue_total
from dotmac_integration.models import TenantSourceMark
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import open_books
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CONTROLLER, JOURNAL_POSTER, SETUP


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E11")
def test_a_days_total_is_booked_once(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    document = str(uuid4())
    content = {
        "number": 1,
        "owner": "billing",
        "document": ["daily_total", document],
        "members": ["one", "two"],
        "day": datetime.now(UTC).date().isoformat(),
        "currency": "NGN",
        "lines": [
            ["role:receivable", "200.00", "0", [], []],
            ["role:revenue", "0", "200.00", [], [["revenue_class", "services"]]],
        ],
    }
    record = SimpleNamespace(
        tenant_id=cast.organisation,
        installation_id=uuid4(),
        payload={"id": document, "record": content},
    )
    with cast.staff("integrator", frozenset()) as ctx:
        queue_total(ctx.db, record)
        queue_total(ctx.db, record)
    for _ in range(2):  # the queued work, and a repeat of it
        with (
            job_run("accounting:book_daily_total"),
            tenant_session(cast.engine, cast.organisation) as db,
        ):
            book_total(
                db,
                TotalArgs(content=content),
                SimpleNamespace(tenant_id=cast.organisation),
            )
    with cast.staff("accounts", frozenset({"accounting.account.read"})) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == Decimal("200.00")
        assert balance(ctx, held.ids["account:revenue"]) == Decimal("-200.00")


@pytest.mark.journey("E11")
def test_a_total_made_again_after_a_restore_is_booked_once(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-1801. The sender's restored database gives the same total a new row id;
    the queued work is run as it was queued."""
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    today = datetime.now(UTC).date()
    # last month, so that it can be closed; in January the books open last year
    day = (today.replace(day=1) - timedelta(days=1)).replace(day=15)
    connection = uuid4()

    def total(number: int, amount: str, member: str) -> dict:
        return {
            "number": number,
            "owner": "billing",
            "members": [["billing", "posting", member, "book"]],
            "day": day.isoformat(),
            "currency": "NGN",
            "lines": [
                ["role:receivable", amount, "0", [], []],
                ["role:revenue", "0", amount, [], [["revenue_class", "services"]]],
            ],
        }

    def told(content: dict) -> None:
        record = SimpleNamespace(
            tenant_id=cast.organisation,
            installation_id=connection,
            payload={
                "id": str(uuid4()),
                "record": content,
                "source_application": "sub",
            },
        )
        queued: list[TotalArgs] = []
        with monkeypatch.context() as patched:
            patched.setattr(
                dotmac_durable_timers,
                "enqueue_task",
                lambda db, **kw: queued.append(kw["args"]),
            )
            with cast.staff("integrator", frozenset()) as ctx:
                queue_total(ctx.db, record)
        if not queued:
            return
        with (
            job_run("accounting:book_daily_total"),
            tenant_session(cast.engine, cast.organisation) as db,
        ):
            book_total(db, queued[-1], SimpleNamespace(tenant_id=cast.organisation))

    def booked(once: str, kept: int) -> None:
        with cast.staff("accounts", frozenset({"accounting.account.read"})) as ctx:
            assert balance(ctx, held.ids["account:receivable"]) == Decimal(once)
            refused = ctx.db.scalars(
                select(RefusedBooking).where(
                    RefusedBooking.tenant_id == ctx.tenant_id,
                    RefusedBooking.settled_at.is_(None),
                )
            ).all()
            assert len(refused) == kept

    told(total(1, "200.00", "one"))
    told(total(1, "200.00", "one"))  # after the restore
    booked("200.00", 0)
    # the document is a new one: it may be another sale of the same amounts
    with pytest.raises(ValueError, match="same amounts, other documents"):
        told(total(1, "200.00", "one-made-again"))
    # stands for a person's press on the connection's page
    monkeypatch.setattr(
        control_figures,
        "confirmed_since",
        lambda db, tenant_id, application: datetime.now(UTC) + timedelta(minutes=1),
    )
    with pytest.raises(ValueError, match="same amounts, other documents"):
        told(total(1, "200.00", "one-made-again"))
    booked("200.00", 0)
    with cast.staff("accounts", frozenset()) as ctx:
        (check,) = (
            c for c in control_figures.CHECKS if c.code.endswith("same_amounts")
        )
        assert not check.find(ctx.db, ctx.tenant_id)
    with pytest.raises(ValueError, match="another total"):
        told(total(1, "250.00", "one"))
    booked("200.00", 0)

    with cast.staff("controller", CONTROLLER) as ctx:
        month = _month_of(ctx, day)
    # the sender says that was all up to the end of the month
    body = {
        "number": 1,
        "piece": [1, 1],
        "owner": "billing",
        "day": today.replace(day=1).isoformat(),
        "receivable_role": "receivable",
        "tax_roles": [],
        "totals": [],
        "moved": [],
        "documents": [],
        "owed": [["NGN", "0", "0", 0]],
        "tax": [],
        "without_order": [],
        "high": {"NGN": 1},
    }
    body["checksum"] = control_figures.fingerprint_of(body)
    with cast.staff("integrator", frozenset()) as ctx:
        control_figures.receive(
            ctx.db,
            SimpleNamespace(
                tenant_id=cast.organisation,
                installation_id=connection,
                payload={"record": body, "source_application": "sub"},
            ),
        )
    with cast.app_key(), cast.staff("controller", CONTROLLER) as ctx:
        carry_out(ctx, FiscalPeriod, "close", month, key=f"{key}:close")
    told(total(1, "200.00", "one"))
    booked("200.00", 0)
    # something really new for that day shows: kept until the month is reopened
    told(total(2, "50.00", "two"))
    booked("200.00", 1)


def _month_of(ctx, day: date) -> UUID:  # type: ignore[no-untyped-def]
    found = ctx.db.scalars(
        select(FiscalPeriod).where(
            FiscalPeriod.tenant_id == ctx.tenant_id,
            FiscalPeriod.start_date <= day,
            FiscalPeriod.end_date >= day,
        )
    ).one()
    return UUID(str(found.id))


@pytest.mark.journey("E11")
def test_after_a_restore_shifted_numbers_book_nothing_twice(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-1806, D-2057. A late document takes the lost day's number and waits
    until a person books it, the lost day comes under the next; then another
    lost day comes back with other amounts: it is not booked beside the booked
    one; a person's one press takes that one out and books it."""
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    today = datetime.now(UTC).date()
    month = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    eighth, ninth, tenth = (month.replace(day=d) for d in (8, 9, 10))
    connection = uuid4()

    def told(
        row_id: str,
        number: int,
        day: date,
        amount: str,
        mark: str,
        document: str = "",
    ) -> None:
        content = {
            "number": number,
            "owner": "billing",
            "members": [["billing", "posting", document or row_id, "book"]],
            "day": day.isoformat(),
            "currency": "NGN",
            "lines": [
                ["role:receivable", amount, "0", [], []],
                ["role:revenue", "0", amount, [], [["revenue_class", "services"]]],
            ],
        }
        record = SimpleNamespace(
            tenant_id=cast.organisation,
            installation_id=connection,
            payload={
                "id": row_id,
                "record": content,
                "source_application": "sub",
                "restore": mark,
            },
        )
        queued: list[TotalArgs] = []
        with monkeypatch.context() as patched:
            patched.setattr(
                dotmac_durable_timers,
                "enqueue_task",
                lambda db, **kw: queued.append(kw["args"]),
            )
            with cast.staff("integrator", frozenset()) as ctx:
                queue_total(ctx.db, record)
        for args in queued:
            with (
                job_run("accounting:book_daily_total"),
                tenant_session(cast.engine, cast.organisation) as db,
            ):
                book_total(db, args, SimpleNamespace(tenant_id=cast.organisation))

    def books(amount: str, open_lines: int) -> list[RefusedBooking]:
        with cast.staff("accounts", frozenset({"accounting.account.read"})) as ctx:
            assert balance(ctx, held.ids["account:receivable"]) == Decimal(amount)
            found = ctx.db.scalars(
                select(RefusedBooking).where(
                    RefusedBooking.tenant_id == ctx.tenant_id,
                    RefusedBooking.settled_at.is_(None),
                )
            ).all()
            assert len(found) == open_lines
            return list(found)

    told("a", 1, eighth, "100.00", "")
    told("b", 2, ninth, "250.00", "")
    told("t", 3, tenth, "40.00", "")
    books("390.00", 0)
    # the restore is confirmed; nobody has said yet that it was compared
    later = datetime.now(UTC) + timedelta(minutes=1)
    with tenant_session(cast.engine, cast.organisation) as db:
        db.add(
            TenantSourceMark(
                tenant_id=cast.organisation,
                application="sub",
                mark="after",
                mark_since=later,
                confirmed_at=later,
            )
        )
    told("a", 1, eighth, "100.00", "after")  # the sender still has it
    told("c", 2, eighth, "10.00", "after")  # a late document takes number 2
    told("d", 4, ninth, "250.00", "after", "b")  # the lost day's documents again
    (late,) = books("390.00", 1)
    with (
        cast.staff("controller", CONTROLLER) as ctx,
        pytest.raises(ActionForbidden),
    ):
        carry_out(ctx, RefusedBooking, "book_again", late.id, key=f"{key}:no-right")
    books("390.00", 1)
    with cast.staff("poster", JOURNAL_POSTER) as ctx:
        carry_out(ctx, RefusedBooking, "book_again", late.id, key=f"{key}:late")
    books("400.00", 0)
    told("e", 3, tenth, "45.00", "after")  # other amounts than the lost one
    # the lost one goes out and this one comes in, by one press
    line = next(one for one in books("400.00", 2) if one.amount == Decimal("45"))
    with cast.staff("poster", JOURNAL_POSTER) as ctx:
        carry_out(ctx, RefusedBooking, "book_again", line.id, key=f"{key}:again")
    books("405.00", 0)
