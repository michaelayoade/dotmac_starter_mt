"""An unpaid invoice: the customer is reminded, then the service is stopped; they
pay by transfer and it is given back.

The days are passed by telling the chasing job it is later (a stand-in). Written
new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing import overdue
from dotmac_collections import chasing_job, settings
from dotmac_collections.chasing_models import ChasingCase
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import DatasetQuery, Viewer
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.list_bulk import preview_bulk
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_subscriptions.models import SubscriptionContract
from dotmac_template_studio.models import NoticeMessage
from sqlalchemy import func, select

from app.example import service_wiring
from tests.scenarios.equipment import StandIn, login_for, on, run, sends_to
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, Missing, carry_out, gap, kind
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CHASER, FINANCE, SETUP, of
from tests.scenarios.service_of import make_service
from tests.scenarios.test_transfer_proof import pay_by_slip, statement_line


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def chasing_on(cast: Cast) -> None:
    ready = planted(settings, "STOPS_READY", True)  # stops are not offered yet
    with ready, cast.staff("setup", SETUP) as ctx:
        for spec in (settings.ON, settings.STOP_ON, settings.STOP_WHEN_NOT_REACHED):
            upsert_by_key(
                ctx.db, spec.domain, spec.key, "true", tenant_id=ctx.tenant_id
            )


def chase(cast: Cast, days: int) -> None:
    """The day's chasing, ``days`` from today, in working hours."""
    at_ten = datetime.now(UTC).replace(hour=10, minute=0, second=0, microsecond=0)
    later = at_ten + timedelta(days=days)
    ready = planted(settings, "STOPS_READY", True)
    with ready, planted(chasing_job, "_now", lambda _db: later):
        cast.run_job("collections", "chase_overdue")


def overdue_are(cast: Cast, count: int, open_sum: Decimal) -> None:
    """What the overdue figure reads at the end of the twentieth day from now."""
    with cast.acting("overdue reader", "head_of_finance") as ctx:
        query = DatasetQuery(
            viewer=Viewer(ctx.actor.id, ctx.can, "staff"),
            columns=("open",),
            filters={},
            after=None,
            limit=50,
            period_end=ctx.now.date() + timedelta(days=20),
        )
        data = overdue.DATASETS[0]
        rows = data.reader.page(ctx.db, TenantScope(ctx.tenant_id), query).rows
        assert len(rows) == count, rows
        assert sum((row["open"] for row in rows), Decimal(0)) == open_sum, rows


def _remind_now(cast: Cast, case_of, run: str) -> None:  # type: ignore[no-untyped-def]
    """A person sends one more reminder from the ticked case, seen first; not a
    second one the same day, and not by somebody without that right."""
    spec = kind("chasing_case").kind.declared.spec
    right = ("collections.chasing_case.remind",)

    def told(ctx) -> int:  # type: ignore[no-untyped-def]
        return ctx.db.scalar(
            select(func.count())
            .select_from(NoticeMessage)
            .where(
                NoticeMessage.tenant_id == ctx.tenant_id,
                NoticeMessage.notice_code.like("collections.%"),
            )
        )

    def press(ctx, key: str) -> None:  # type: ignore[no-untyped-def]
        later = replace(ctx, now=ctx.now + timedelta(days=12))
        carry_out(later, ChasingCase, "remind", case_of(ctx).id, key=key)

    # may read the case, not send
    with (
        pytest.raises(ActionForbidden, match=r"^remind$"),
        cast.staff("chaser", of(CHASER)) as ctx,
    ):
        press(ctx, f"{run}:no")
    with cast.staff("reminder sender", of(CHASER + right)) as ctx:
        later = replace(ctx, now=ctx.now + timedelta(days=12))
        shown = preview_bulk(
            later, spec, "remind", [str(case_of(ctx).id)], key=run.encode()
        )
        assert shown.lines, "the invoice to be named is not shown"
        before = told(ctx)
        press(ctx, f"{run}:remind")
        assert told(ctx) == before + 1, "no reminder was made"
    # already reminded that day
    with (
        pytest.raises(ActionRefused, match=r"collections\.reminder\.already_reminded"),
        cast.staff("reminder sender", of(CHASER + right)) as ctx,
    ):
        press(ctx, f"{run}:again")


@pytest.mark.journey("J38")
def test_an_unpaid_invoice(cast: Cast) -> None:
    # a stand-in: the company is charging, so non-payment may switch off
    with planted(service_wiring, "charging_on", lambda *_: True):
        _unpaid_then_paid(cast)


def _unpaid_then_paid(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid", service=True)
    far = StandIn()
    sends_to(cast, held, key, "radius-1")
    service_record = make_service(cast, held, key)
    cast.run_job("services", "run_services")
    name = login_for(cast, held, key, service_record)
    run(cast, far)
    assert far.logins(name) and on(far.logins(name)[-1]), "no line to cut off"
    chasing_on(cast)
    account = UUID(held.ids["account_of_customer"])
    subscription = UUID(held.ids["subscription"])

    def case_of(ctx):  # type: ignore[no-untyped-def]
        return ctx.db.scalars(
            select(ChasingCase).where(
                ChasingCase.tenant_id == ctx.tenant_id,
                ChasingCase.account_id == account,
            )
        ).one()

    chase(cast, 10)
    overdue_are(cast, 1, Decimal("107.50"))
    with cast.staff("chaser", of(CHASER)) as ctx:
        case = case_of(ctx)
        assert case.stopped_at is None, "stopped before the warning had its time"
        assert case.warned, "overdue and no warning was made"
    _remind_now(cast, case_of, held.run)
    # every day: a case nobody looked at for days is warned anew, not stopped
    for days in range(11, 21):
        chase(cast, days)
    with cast.staff("chaser", of(CHASER)) as ctx:
        assert case_of(ctx).stopped_at, "never stopped"
        service = ctx.db.get(SubscriptionContract, subscription)
        assert str(service.status) != "active", "the case stops, the service runs on"
    cast.run_job("services", "run_services")
    run(cast, far)
    assert not on(far.logins(name)[-1]), "not paid, and still on at the server"
    # by hand: 100.00 and 7.5% VAT, nothing received
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == Decimal("107.50")
    line = statement_line(cast, held, key)
    pay_by_slip(cast, held, key, line)
    chase(cast, 21)
    with cast.staff("chaser", of(CHASER)) as ctx:
        assert case_of(ctx).closed_on, "paid and still chased"
        service = ctx.db.get(SubscriptionContract, subscription)
        assert str(service.status) == "active", "paid and still cut off"
    cast.run_job("services", "run_services")
    run(cast, far)
    assert on(far.logins(name)[-1]), "paid, and not on again at the server"
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == 0
    overdue_are(cast, 0, Decimal(0))
    raise Missing(
        "overdue and cut off, not fully played:\n"
        + "\n".join(
            (
                gap("network control", "a real server confirming what it holds"),
                gap(
                    "network",
                    "stopping for non-payment isn't offered yet (STOPS_READY: "
                    "D-537, D-563, D-564, D-567, D-568)",
                ),
                gap(
                    "billing",
                    "a service is charged by the product itself: "
                    "charging can't be switched on yet",
                ),
            )
        )
    )
