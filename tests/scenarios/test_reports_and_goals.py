"""A report is saved, shared with a role and sent by hand, to a colleague as a
link and to somebody outside as a file. One person's figure is read, and a goal
that follows it is brought up to date by the daily job.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.measures import MeasureRefused, read
from dotmac_kernel.report_declarations import ReportShape
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.web_surfaces import STAFF
from dotmac_performance.goals import Goal
from dotmac_reporting import emailing, exports, figures
from dotmac_reporting.errors import ReportingRefused
from dotmac_ticketing.models import TenantTicket

from tests.scenarios.access import addressed
from tests.scenarios.journey import Held, Missing, act, carry_out, gap, make
from tests.scenarios.people import Cast, reached_at
from tests.scenarios.roles import HR, SUPPORT

_DATA = "accounting.posted_line"
_COLUMNS = ("posting_date", "account_code", "debit", "credit")
_SENDER = frozenset(
    {
        "reporting.reports.read",
        "reporting.views.share",
        "accounting.report.read",
        "accounting.report.export",
    }
)
_LEAD = frozenset(
    {
        "performance.goal.read",
        "performance.goal.change",
        "people.employee.read",
        "ticketing.read",
        "ticketing.staff_figures",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J65", part=True)
def test_a_report_is_saved_shared_and_sent(cast: Cast) -> None:
    held = Held()
    colleague, address = addressed(cast, "colleague", "accountant", held.run)
    shape = ReportShape(_DATA, columns=_COLUMNS)

    with (
        cast.staff("manager", _SENDER) as ctx,
    ):
        scope = TenantScope(ctx.tenant_id)
        viewer = Viewer(UUID(ctx.actor_id), ctx.can, STAFF)
        view = figures.save_view(
            ctx.db,
            scope=scope,
            viewer=viewer,
            name=f"Ledger {held.run[:6]}",
            shape=shape,
            shared_roles=("accountant",),
        )
        ref = f"view:{view.id}"
        say = {
            "scope": scope,
            "viewer": viewer,
            "to": colleague,
            "address": address,
            "ref": ref,
            "dataset_code": _DATA,
            "title": view.name,
            "path": f"/reports/{view.id}",
            "now": ctx.now,
        }
        # a link that could not be opened from outside is not sent
        with pytest.raises(ReportingRefused):
            emailing.send_link(ctx.db, **say)
        try:
            with pytest.MonkeyPatch.context() as env:
                env.setenv("BRAND_APP_URL", "https://walk.invalid")
                reset_brand_cache()
                assert emailing.send_link(ctx.db, **say) is None, "sent already"
                assert emailing.send_link(ctx.db, **say) is not None, "sent twice"
        finally:
            reset_brand_cache()

        kept = exports.keep_figures(
            ctx.db,
            scope=scope,
            viewer=viewer,
            dataset_code=_DATA,
            columns=_COLUMNS,
            filters={},
            period=(None, None),
            content=",".join(_COLUMNS).encode(),
            lines=0,
            now=ctx.now,
        )
        outside = f"auditor-{held.run[:8]}@example.com"
        sent = emailing.send_file(
            ctx.db,
            scope=scope,
            viewer=viewer,
            export_id=kept.id,
            address=outside,
            now=ctx.now,
        )
        assert sent.earlier is None
        again = emailing.send_file(
            ctx.db,
            scope=scope,
            viewer=viewer,
            export_id=kept.id,
            address=outside,
            now=ctx.now,
        )
        assert again.dispatch_id == sent.dispatch_id and again.earlier is not None

    with (
        cast.acting("colleague", "accountant") as ctx,
    ):
        scope = TenantScope(ctx.tenant_id)
        viewer = Viewer(colleague, ctx.can, STAFF)
        found = figures.saved_views(ctx.db, scope=scope, viewer=viewer)
        assert view.id in {item.id for item in found}, "the shared view is not theirs"

    raise Missing(
        "business reports, not fully played:\n"
        + "\n".join((gap("analytics", "AI insights come from stage 5"),))
    )


@pytest.mark.journey("J66", part=True)
def test_a_goal_follows_a_persons_figure(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    agent = cast.hired("agent A", "agent")

    with cast.staff("agent A", SUPPORT) as ctx:
        make(
            ctx,
            held,
            f"{key}:ticket",
            "ticket",
            "ticket",
            given={"title": "No service", "description": "Line down"},
        )
    for step in ("take", "resolve"):
        with cast.staff("agent A", SUPPORT) as ctx:
            carry_out(
                ctx,
                TenantTicket,
                step,
                UUID(held.ids["ticket"]),
                key=f"{key}:{step}",
            )

    with cast.staff("hr", HR) as ctx:
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={
                "contact": reached_at(ctx, agent),
                "use_them": "on",
                "joined_on": today.isoformat(),
            },
        )
    with cast.staff("lead", _LEAD) as ctx:
        make(
            ctx,
            held,
            f"{key}:goal",
            "goal",
            "goal",
            given={
                "employee_id": held.ids["employee"],
                "name": "Solve tickets",
                "from_day": today.isoformat(),
                "until_day": (today + timedelta(days=30)).isoformat(),
                "target": "1",
                "measure": "ticketing.solved",
            },
        )
    with cast.staff("lead", _LEAD) as ctx:
        act(ctx, held, f"{key}:start", "goal", "goal", "start")

    cast.run_job("performance", "performance.daily")

    days = {
        "first": today - timedelta(days=1),
        "last": today + timedelta(days=1),
        "zone": UTC,
        "person_id": agent,
    }
    with cast.staff("lead", _LEAD) as ctx:
        goal = ctx.db.get(Goal, UUID(held.ids["goal"]))
        assert goal is not None and goal.achieved == Decimal(1), "not brought"
        viewer = Viewer(UUID(ctx.actor_id), ctx.can, STAFF)
        said = read(ctx.db, ctx.tenant_id, viewer, "ticketing.solved", **days)
        assert said.value == 1
    with cast.staff("agent A", SUPPORT) as ctx:
        own = Viewer(agent, ctx.can, STAFF)
        assert read(ctx.db, ctx.tenant_id, own, "ticketing.solved", **days).value == 1
    with cast.staff("second onlooker", SUPPORT) as ctx:
        other = Viewer(UUID(ctx.actor_id), ctx.can, STAFF)
        with pytest.raises(MeasureRefused):
            read(ctx.db, ctx.tenant_id, other, "ticketing.solved", **days)

    raise Missing(
        "figures per person, not fully played:\n"
        + "\n".join(
            (
                gap(
                    "performance",
                    "a person's own goals, opened by themselves, are not walked",
                ),
                gap("analytics", "AI insights come from stage 5"),
            )
        )
    )
