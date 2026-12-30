"""A report saved onto a dashboard is worked out on the dashboards page, and
its link is sent to a colleague by hand, each by the page's own handler.

Both are hired with a role of the pack, and who may see and send is the
product's own answer. Stood in: the app's public address, the drawing of the
page and its own addresses. Mail leaves nowhere. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from dotmac_kernel.models import Party
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_reporting import emailing, web
from dotmac_reporting.access import Viewer
from dotmac_reporting.figures import reports_for, save_view
from dotmac_reporting.words import words_for

from app.example.main import app
from tests.scenarios.books import open_account, open_books
from tests.scenarios.journals import booked
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP
from tests.scenarios.signed_in import not_drawn, signed_in

DATA = "accounting.trial_balance"
#: The super administrator, who holds every right.
BOSS = ("first administrator", "staff")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _path(request: Any, local: str, **params: object) -> str:
    return f"/reporting/{local}"


@pytest.mark.journey("E73", part=True)
def test_a_dashboard_is_read_and_a_report_sent(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    board = f"Board {held.run[:8]}"
    address = f"colleague-{held.run[:8]}@example.com"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        expense = open_account(ctx, held, "expense", "cost")
        owed = open_account(ctx, held, "accrued", "owed")
    booked(cast, held, key, "accrual", today, ((expense, owed, "70.00"),))
    cast.hired(*BOSS)
    with cast.acting("colleague", "accountant") as ctx:
        colleague = ctx.actor.id
        ctx.db.get(Party, colleague).email = address

    with (
        planted(
            emailing,
            "outside_address",
            lambda db, tenant, path: f"https://walk.invalid{path}",
        ),
        planted(web, "render", not_drawn),
        planted(web, "surface_path", _path),
        # keeping a shared report is the administrator's: every right
        cast.acting(*BOSS) as ctx,
        signed_in(ctx, "/reporting/dashboards") as (
            request,
            tenant,
            _,
        ),
    ):
        viewer = Viewer(ctx.actor.id, ctx.can, "staff")
        offered = {item.code: item for item in reports_for(viewer)}
        caller = web._Caller(
            request,
            ctx.db,
            tenant,
            viewer,
            words_for(app.state.wording_registry, ctx.db, ctx.tenant_id),
        )
        saved = save_view(
            ctx.db,
            scope=caller.scope,
            viewer=viewer,
            name=f"Balance {held.run[:8]}",
            shape=replace(offered[DATA].shape, columns=("code", "debit")),
            shared=True,
            dashboard=board,
        )
        answer = web.dashboards_page(caller)
        parts = answer.context["boards"][board]
        assert [part["name"] for part in parts] == [saved.name]
        assert not parts[0].get("error"), parts[0]
        assert parts[0]["count"] >= 2, "the figures are not worked out"
        said = web.email_report({"ref": saved.ref, "send_to": address}, caller)
        assert said.status_code == 303, "the link is not sent"
        assert "sent=" in said.headers["location"]
