"""A service handed to another system and taken back, with a real database: in
the middle of a paid period, said twice, two at once, and ended meanwhile.

Written new, not run."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from uuid import UUID

import pytest
from dotmac_kernel.commands import Key
from dotmac_kernel.list_action import ActionRefused
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_subscriptions import handover
from dotmac_subscriptions.charges import charge_account, company_midnight
from dotmac_subscriptions.definitions import SAY_CHARGED_RIGHT, WRITE
from dotmac_subscriptions.handover import Day, Said, say
from dotmac_subscriptions.models import (
    SubscriptionContract,
    SubscriptionHandover,
    SubscriptionHandoverLine,
    SubscriptionLineCharge,
)
from dotmac_subscriptions.settings import HANDOVER_ALLOWED
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError

from tests.scenarios.journey import Held
from tests.scenarios.journey import carry_out as journey_press
from tests.scenarios.people import Cast
from tests.scenarios.roles import CHARGE, FINANCE, OFFICE, of
from tests.scenarios.running import paying_customer
from tests.test_every_kind import database, world  # noqa: F401  (fixtures)

SAYS = OFFICE | {SAY_CHARGED_RIGHT, WRITE, "subscriptions.subscription.cancel"}


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:  # noqa: F811
    made = Cast(world, database)
    yield made
    made.close()


def _paying(cast: Cast) -> tuple[UUID, UUID]:
    """A prepaid service whose period is paid, and handing over switched on."""
    held = Held()
    paying_customer(cast, held, f"handover:{held.run}")
    with cast.staff("settings", SAYS) as ctx:
        upsert_by_key(
            ctx.db,
            HANDOVER_ALLOWED.domain,
            HANDOVER_ALLOWED.key,
            True,
            tenant_id=ctx.tenant_id,
        )
    return UUID(held.ids["subscription"]), UUID(held.ids["account_of_customer"])


def _rows(ctx, contract_id: UUID, model) -> int:
    return ctx.db.scalar(
        select(func.count())
        .select_from(model)
        .where(model.tenant_id == ctx.tenant_id, model.contract_id == contract_id)
    )


def _away(cast: Cast, service: UUID) -> None:
    with cast.staff("desk", SAYS) as ctx:
        assert say(ctx, service, Said("elsewhere", "moved to the other system"))


def _paid_to(ctx, service: UUID) -> date:
    contract = ctx.db.get(SubscriptionContract, service)
    plan = handover.plan(
        ctx, contract, Said("last_day", "look", day=Day(date(2000, 1, 1)))
    )
    assert handover.BEFORE_BILLED in plan.problems
    rows = ctx.db.scalars(
        select(SubscriptionLineCharge).where(
            SubscriptionLineCharge.contract_id == service
        )
    ).all()
    end = handover.billed_to(ctx.db, ctx.tenant_id, list(rows))
    assert end is not None
    return end


def test_in_the_middle_of_a_paid_period(cast: Cast) -> None:
    service, account = _paying(cast)
    _away(cast, service)
    with cast.staff("desk", SAYS) as ctx:
        end = _paid_to(ctx, service)
    early = Said("last_day", "their books", day=Day(end - timedelta(days=2)))
    with cast.staff("desk", SAYS) as ctx, pytest.raises(ActionRefused) as refused:
        say(ctx, service, early)
    assert refused.value.word == handover.BEFORE_BILLED

    with cast.staff("desk", SAYS) as ctx:
        assert say(ctx, service, Said("last_day", "w", day=Day(end)))
    with cast.staff("billing run", of(CHARGE)) as ctx:
        report = charge_account(ctx, account, ctx.now, date(2000, 1, 1), saving=False)
        assert not report.charges, "a day paid elsewhere was asked here"


def test_said_twice_is_done_once(cast: Cast) -> None:
    service, _account = _paying(cast)
    _away(cast, service)
    with cast.staff("desk", SAYS) as ctx:
        said = Said("last_day", "w", day=Day(_paid_to(ctx, service)))
        assert say(ctx, service, said)
    with cast.staff("desk", SAYS) as ctx:
        records = _rows(ctx, service, SubscriptionHandover)
        charged = _rows(ctx, service, SubscriptionLineCharge)
        assert say(ctx, service, said) is False
        assert _rows(ctx, service, SubscriptionHandover) == records
        assert _rows(ctx, service, SubscriptionLineCharge) == charged


def test_two_at_once_stand_in_a_row(cast: Cast) -> None:
    service, _account = _paying(cast)
    said = Said("elsewhere", "moved", reference="theirs-1")
    with cast.staff("desk", SAYS) as first:
        assert say(first, service, said)  # not saved yet: holds the lock
        with pytest.raises(OperationalError), cast.staff("second desk", SAYS) as other:
            other.db.execute(text("SET LOCAL lock_timeout = '1s'"))
            say(other, service, said)
    with cast.staff("second desk", SAYS) as other:
        assert say(other, service, said) is False
        assert _rows(other, service, SubscriptionHandover) == 1


def test_two_services_at_once_take_turns(cast: Cast) -> None:
    """D-1185: two different services, by the page's "Who charges it". The
    second waits for the first, so it sees what the first has done."""
    first, _ = _paying(cast)
    second, _ = _paying(cast)

    def press(ctx, service: UUID, once: str) -> None:
        journey_press(
            ctx,
            SubscriptionContract,
            "charged_by",
            service,
            key=once,
            values={"answer": "elsewhere", "why": "moved"},
        )

    with cast.staff("desk", SAYS) as ctx:
        press(ctx, first, f"away:{first}")  # not saved yet: holds the turn
        with (
            pytest.raises(OperationalError),  # the lock wait
            cast.staff("second desk", SAYS) as other,
        ):
            other.db.execute(text("SET LOCAL lock_timeout = '1s'"))
            press(other, second, f"away:{second}")
    with cast.staff("second desk", SAYS) as other:
        press(other, second, f"away-again:{second}")
        assert other.db.get(SubscriptionContract, second).charged_elsewhere


def test_ended_there_meanwhile(cast: Cast) -> None:
    service, account = _paying(cast)
    _away(cast, service)
    with cast.staff("desk", SAYS | FINANCE) as ctx:
        end = _paid_to(ctx, service)
        carry_out(
            ctx,
            SubscriptionContract,
            "cancel",
            service,
            key=Key("form", f"cancel:{service}"),
            reason="Ended in the other system",
        )
        contract = ctx.db.get(SubscriptionContract, service)
        assert contract.end_owed is False, "nothing is owed here for their days"
        ended = contract.ended_on
    with cast.staff("desk", SAYS) as ctx, pytest.raises(ActionRefused) as refused:
        say(ctx, service, Said("last_day", "w", day=Day(max(end, ended))))
    assert refused.value.word == handover.AFTER_END
    with cast.staff("billing run", of(CHARGE)) as ctx:
        report = charge_account(ctx, account, ctx.now, date(2000, 1, 1), saving=False)
        assert not report.charges


def test_the_press_taken_back_in_a_paid_period(cast: Cast) -> None:
    service, account = _paying(cast)
    with cast.staff("desk", SAYS) as ctx:
        end = _paid_to(ctx, service)
    _away(cast, service)  # by mistake
    with cast.staff("desk", SAYS) as ctx:
        assert say(ctx, service, Said("nothing", "pressed by mistake"))
    with cast.staff("desk", SAYS) as ctx:
        newest = ctx.db.scalars(
            select(SubscriptionLineCharge)
            .where(SubscriptionLineCharge.contract_id == service)
            .order_by(SubscriptionLineCharge.number.desc())
            .limit(1)
        ).one()
        assert newest.starts_at >= company_midnight(ctx.db, ctx.tenant_id, end)
    with cast.staff("billing run", of(CHARGE)) as ctx:
        report = charge_account(ctx, account, ctx.now, date(2000, 1, 1), saving=False)
        assert not report.charges, "the paid period was asked again"


def test_handing_to_another_system_names_the_day(cast: Cast) -> None:
    service, _account = _paying(cast)
    with cast.staff("desk", SAYS) as ctx:
        last = _paid_to(ctx, service) - timedelta(days=1)
        shown = handover.handover_preview(
            ctx, str(service), {"answer": "elsewhere", "why": "moved"}
        )
        assert f"Billed here up to {last:%d %B %Y}" in shown.rows[0][-1]
        assert "Extra use here is not asked" in shown.rows[0][-1]
    _away(cast, service)
    with cast.staff("desk", SAYS) as ctx:
        days = ctx.db.scalars(select(SubscriptionHandoverLine.last_day)).all()
        assert last in days
