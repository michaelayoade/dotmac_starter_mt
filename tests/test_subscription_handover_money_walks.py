"""With a real database: a plan change on either side of the said day, the final
bill of a service paid elsewhere, and one ended while another system charged it.

Written new, not run."""

from __future__ import annotations

from datetime import date, timedelta
from uuid import UUID

import pytest
from dotmac_kernel.commands import Key
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_subscriptions import handover
from dotmac_subscriptions.charges import company_midnight, final_charges
from dotmac_subscriptions.handed_over_ready import _nothing_left
from dotmac_subscriptions.handover import Day, Said, say
from dotmac_subscriptions.models import Offer, SubscriptionContract
from dotmac_subscriptions.plan_change import change_plan
from dotmac_subscriptions.settings import HANDOVER_ALLOWED
from sqlalchemy import select

from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.roles import FINANCE
from tests.scenarios.roles import SETUP as _SETUP
from tests.scenarios.selling import (
    _account,
    _customer,
    _plan,
    _subscribe,
    _tax_code,
    _terms,
)
from tests.test_every_kind import database, world  # noqa: F401  (fixtures)
from tests.test_subscription_handover_walks import (
    SAYS,
    _away,
    _paid_to,
    _paying,
    cast,  # noqa: F401  (fixture)
)


def _switch_on(ctx) -> None:
    upsert_by_key(
        ctx.db,
        HANDOVER_ALLOWED.domain,
        HANDOVER_ALLOWED.key,
        True,
        tenant_id=ctx.tenant_id,
    )


def _second_plan(cast: Cast) -> str:  # noqa: F811
    held = Held()
    with cast.staff("walk plan", SAYS | _SETUP) as ctx:
        _plan(ctx, held, f"second:{held.run}")
        return ctx.db.scalar(
            select(Offer.code).where(Offer.id == UUID(held.ids["plan"]))
        )


def _change(ctx, service: UUID, code: str, *, at_once: bool):
    return change_plan(
        ctx.db,
        ctx.tenant_id,
        service,
        code,
        at_once=at_once,
        request=f"walk:{service}:{at_once}",
        actor=ctx.actor_id,
        now=ctx.now,
        outside_family="walk",
    )


def test_a_change_before_the_said_day(cast: Cast) -> None:  # noqa: F811
    service, _account_id = _paying(cast)
    code = _second_plan(cast)
    _away(cast, service)
    with cast.staff("desk", SAYS) as ctx:
        end = _paid_to(ctx, service)
        assert say(ctx, service, Said("last_day", "w", day=Day(end)))

    with cast.staff("desk", SAYS) as ctx:
        later = _change(ctx, service, code, at_once=False)

        first = company_midnight(ctx.db, ctx.tenant_id, end + timedelta(days=1))
        assert later.starts_at >= first, "changed inside the days paid elsewhere"
        assert later.due_now == 0


def test_a_change_after_the_said_day(cast: Cast) -> None:  # noqa: F811
    """Sold here, never billed, charged elsewhere until yesterday."""
    held = Held()
    key = f"handover:{held.run}"
    with cast.staff("walk setup", SAYS | _SETUP) as ctx:
        for name, step in (
            ("terms", _terms),
            ("plan", _plan),
            ("tax", _tax_code),
            ("customer", _customer),
            ("account", _account),
            ("subscribe", _subscribe),
        ):
            step(ctx, held, f"{key}:{name}")
        _switch_on(ctx)
    service = UUID(held.ids["subscription"])
    code = _second_plan(cast)
    _away(cast, service)
    with cast.staff("desk", SAYS) as ctx:
        yesterday = ctx.now.date() - timedelta(days=1)
        assert say(ctx, service, Said("last_day", "w", day=Day(yesterday)))

    with cast.staff("desk", SAYS) as ctx:
        changed = _change(ctx, service, code, at_once=True)

        assert changed.due_now == 0, "a difference for days nobody billed here"


def test_nothing_on_the_final_bill_for_paid_days(cast: Cast) -> None:  # noqa: F811
    service, account = _paying(cast)
    _away(cast, service)
    with cast.staff("desk", SAYS | FINANCE) as ctx:
        end = _paid_to(ctx, service)
        assert say(ctx, service, Said("last_day", "w", day=Day(end)))
        _cancel(ctx, service)
        left: list[tuple[str, str]] = []
        assert final_charges(ctx, account, saving=False, skipped=left) == []


def test_ended_there_is_named_on_the_final_bill(cast: Cast) -> None:  # noqa: F811
    service, account = _paying(cast)
    _away(cast, service)
    with cast.staff("desk", SAYS | FINANCE) as ctx:
        _cancel(ctx, service)
        left: list[tuple[str, str]] = []
        assert final_charges(ctx, account, saving=False, skipped=left) == []
        assert [why for _name, why in left] == ["Last day charged elsewhere not said"]
        assert ctx.db.get(SubscriptionContract, service).end_owed is False


def test_a_day_before_billed_days_stays_refused_after_the_end(
    cast: Cast,  # noqa: F811
) -> None:
    service, _account_id = _paying(cast)
    _away(cast, service)
    with cast.staff("desk", SAYS | FINANCE) as ctx:
        _cancel(ctx, service)
        contract = ctx.db.get(SubscriptionContract, service)
        plan = handover.plan(
            ctx, contract, Said("last_day", "w", day=Day(date(2000, 1, 1)))
        )
        assert handover.BEFORE_BILLED in plan.problems


def _cancel(ctx, service: UUID) -> None:
    carry_out(
        ctx,
        SubscriptionContract,
        "cancel",
        service,
        key=Key("form", f"cancel:{service}"),
        reason="Ended",
    )


def test_readiness_refuses_and_then_passes(cast: Cast) -> None:  # noqa: F811
    service, _account_id = _paying(cast)
    with cast.staff("desk", SAYS) as ctx:
        with pytest.raises(RuntimeError, match="1 services"):
            _nothing_left(ctx.db, ctx.tenant_id)
    _away(cast, service)
    with cast.staff("desk", SAYS) as ctx:
        _nothing_left(ctx.db, ctx.tenant_id)
