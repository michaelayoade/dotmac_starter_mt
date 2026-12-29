"""Charging switched on by the page and run by its job, and a prepaid stop as it
comes live: warned, unpaid, told full days before, then stopped.

The lock on charging is asked as live. A walk that uses this asks for
``reaches_nobody`` and connects its made-up servers as test ones. Only the clock
is told it is later. Written new, not run.
"""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_money_flows import charging_from, service_stops_link
from dotmac_subscriptions import jobs, stop_warnings
from dotmac_subscriptions.charges import line_state
from dotmac_subscriptions.models import SubscriptionLineCharge
from dotmac_subscriptions.settings import PREPAID_WARN_DAYS
from dotmac_template_studio.models import NoticeMessage
from sqlalchemy import select

from tests.scenarios.books import HEAD, open_ahead, open_books_hired
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP
from tests.scenarios.selling import (
    _account,
    _activate,
    _pay,
    _plan,
    _subscribe,
    _tax_code,
    _terms,
    new_customer,
)

if TYPE_CHECKING:
    # outgoing_mail leads back here through invoiced
    from tests.scenarios.outgoing_mail import MailServer

#: Under a day, so that the run's notice is never taken as interrupted.
_BETWEEN_RUNS = timedelta(hours=23)


def later_by(by: timedelta) -> type[datetime]:
    """A clock that is ``by`` ahead."""

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[no-untyped-def, override]
            return datetime.now(tz) + by

    return Later


def charge_services(cast: Cast, held: Held, key: str, stop: str = "no") -> None:
    """New on "Charge services" and "Switch on", by the first administrator."""
    with cast.acting_first() as ctx:
        make(
            ctx,
            held,
            f"{key}:switch",
            "charging",
            "charging_switch",
            given={"why": "Walk", "from_day": ctx.now.date().isoformat()},
        )
    with cast.acting_first() as ctx:
        act(
            ctx,
            held,
            f"{key}:on",
            "charging",
            "charging_switch",
            "switch_on",
            values={"stop_unpaid": stop},
        )
    with tenant_session(cast.engine, cast.organisation) as db:
        assert charging_from(db, cast.organisation), "pressed, and nothing charges"


def periods(cast: Cast, held: Held) -> list[Any]:
    """Where the charge of each period of the subscription stands, in order."""
    with cast.staff("setup", SETUP) as ctx:
        rows = ctx.db.scalars(
            select(SubscriptionLineCharge)
            .where(
                SubscriptionLineCharge.tenant_id == ctx.tenant_id,
                SubscriptionLineCharge.contract_id == UUID(held.ids["subscription"]),
            )
            .order_by(SubscriptionLineCharge.number)
        ).all()
        return [line_state(ctx.db, ctx.tenant_id, row) for row in rows]


def run_charges(cast: Cast, later: timedelta = timedelta()) -> None:
    """The charge run, ``later`` than now where given."""
    with planted(jobs, "datetime", later_by(later)) if later else nullcontext():
        done: Any = cast.run_job("subscriptions", "charge_run")
    assert not done.counters["failed"], done


def charged_by_run(cast: Cast, held: Held, key: str, stop: str = "no") -> None:
    """In place of a straight charge: charging switched on, once per company, the
    run made, and the first period has its own invoice."""
    if "charging" not in held.ids:
        charge_services(cast, held, key, stop=stop)
    run_charges(cast)
    [first] = periods(cast, held)
    assert first.invoice_id, f"no invoice was made for the first period: {first}"


def prepaid_customer(cast: Cast, held: Held, key: str, address: str) -> None:
    """A customer with an address for mail, who paid for one period and was
    charged it by the run, with stops for non-payment switched on. Every page by
    somebody hired with a role of the pack."""
    # invoiced imports this module for its charge by the run
    from tests.scenarios.invoiced import company_and_area

    clerk, desk = ("money clerk", "receivables_clerk"), ("care", "agent")
    open_books_hired(cast, held, f"{key}:books")
    company_and_area(cast, held, f"{key}:company")
    with cast.acting(*HEAD) as ctx:
        _terms(ctx, held, f"{key}:terms")
        _tax_code(ctx, held, f"{key}:tax")
        open_ahead(ctx, held, 33, f"{key}:ahead")
    with cast.acting("products", "commercial_manager") as ctx:
        _plan(ctx, held, f"{key}:plan")
    with cast.acting(*desk) as ctx:
        opened = new_customer(
            ctx,
            "Walk",
            f"Prepaid {held.run[:8]}",
            email=address,
            area=held.ids["area"],
        )
        held.ids["customer"] = str(opened.account.id)
    for who, step in (
        (clerk, _account),
        (desk, _subscribe),
        (clerk, _pay),
        (desk, _activate),
    ):
        with cast.acting(*who) as ctx:
            step(ctx, held, f"{key}:{step.__name__}")
    charged_by_run(cast, held, key, stop="yes")


def told(cast: Cast, mail: MailServer, address: str, code: str) -> None:
    """One message of this kind was queued, and it reaches the customer."""
    with cast.staff("setup", SETUP) as ctx:
        rows = ctx.db.scalars(
            select(NoticeMessage).where(
                NoticeMessage.tenant_id == ctx.tenant_id,
                NoticeMessage.notice_code == code,
                NoticeMessage.channel == "email",
            )
        ).all()
        assert len(rows) == 1, (code, len(rows))
    arrived = mail.deliver()
    assert address in [one.address for one in arrived], (code, arrived)


def _warn_days(cast: Cast) -> int:
    with cast.staff("setup", SETUP) as ctx:
        return int(resolve(ctx.db, PREPAID_WARN_DAYS, tenant_id=ctx.tenant_id))


def warned_and_unpaid(cast: Cast, held: Held, mail: MailServer, address: str) -> None:
    """Warned within the warning's days of the end of the paid time; then the
    next period is due and the money is used up."""
    [first] = periods(cast, held)
    ahead = max(_warn_days(cast) - 1, 1)
    by = first.ends_at - datetime.now(UTC) - timedelta(days=ahead)
    with planted(stop_warnings, "datetime", later_by(by)):
        cast.run_job("subscriptions", "warn_prepaid")
        told(cast, mail, address, "subscriptions.prepaid_ends")
    run_charges(cast, later=timedelta(days=32))
    _, second = periods(cast, held)
    assert second.state == "waiting", f"a period was charged with no money: {second}"


def _catch_up(cast: Cast, mail: MailServer, after: timedelta) -> int:
    done: Any = cast.run_job(
        "money_flows_service_stops",
        "service_stop_catch_up",
        jobs=service_stops_link.module.jobs,
        later=after,
    )
    mail.deliver()
    return int(done.counters["stopped"])


def waiting_is_paid(cast: Cast) -> None:
    """The five-minute run: money that came in pays the charges that wait."""
    said: Any = cast.run_job("money_flows", "waiting_charges")
    assert not said.counters["failed"], said


def stop_after_the_days(cast: Cast, mail: MailServer) -> None:
    """The link's run: nothing stops before the full days since the customer was
    told have passed, and the stop is sent after them."""
    full = timedelta(days=_warn_days(cast))
    after = _BETWEEN_RUNS
    while after < full:
        assert _catch_up(cast, mail, after) == 0, f"stopped after only {after}"
        after += _BETWEEN_RUNS
    assert _catch_up(cast, mail, after) == 1, "told the full days ago, not stopped"
