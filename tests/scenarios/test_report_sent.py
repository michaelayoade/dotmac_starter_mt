"""The head of finance sends a report to somebody outside the company: the file
is made and shown first, goes when it is confirmed, and reaches the mail
server.

The report and e-mail pages' own handlers are called. Who may use reports is the
product's own answer. Stood in: the drawing of the page, its own addresses and
the mail server. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_reporting import web
from dotmac_reporting.access import Viewer
from dotmac_reporting.words import words_for

from app.example.main import app
from tests.scenarios.books import open_account, open_books
from tests.scenarios.journals import booked
from tests.scenarios.journey import Held
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP
from tests.scenarios.signed_in import not_drawn, signed_in

REPORT = "report:accounting.journal_day_book"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _path(request: Any, local: str, **params: object) -> str:
    return f"/reporting/{local}"


@contextmanager
def _finance(cast: Cast) -> Iterator[tuple[Any, Any]]:
    """One request of the head of finance to the report pages, saved at its end."""
    with (
        cast.acting("finance", "head_of_finance") as ctx,
        signed_in(ctx, "/reporting/email") as (request, tenant, _),
    ):
        yield (
            ctx,
            web._Caller(
                request,
                ctx.db,
                tenant,
                Viewer(ctx.actor.id, ctx.can, "staff"),
                words_for(app.state.wording_registry, ctx.db, ctx.tenant_id),
            ),
        )


@pytest.mark.journey("J65")
def test_a_report_is_shown_and_sent_outside(
    cast: Cast, database: dict[str, str]
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date().isoformat()
    outside = f"auditor-{held.run[:8]}@example.com"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        expense = open_account(ctx, held, "expense", "cost")
        owed = open_account(ctx, held, "accrued", "owed")
    booked(
        cast,
        held,
        key,
        "accrual",
        datetime.now(UTC).date(),
        ((expense, owed, "70.00"),),
    )
    cast.hired("finance", "head_of_finance")

    with (
        mail_server(cast, database) as mail,
        planted(web, "render", not_drawn),
        planted(web, "surface_path", _path),
    ):
        asked = {"ref": REPORT, "from": today, "to": today, "send_to": outside}
        with _finance(cast) as (ctx, caller):
            assert ctx.can(web.READ), "the reports page is not theirs"
            shown = web.email_report(dict(asked), caller)
            assert shown.template.endswith("email_preview.html"), shown.context
            assert shown.context["table"]["rows"], "an empty file would go"
        # asked once the showing is saved, or the mail server couldn't see it
        assert not mail.deliver(), "gone before it was confirmed"
        # the confirming is a second request, as from a browser
        with _finance(cast) as (ctx, caller):
            confirmed = web.email_report(
                {
                    **shown.context["carried"],
                    "send_to": shown.context["send_to"],
                    "export_id": shown.context["export_id"],
                    "seal": shown.context["seal"],
                },
                caller,
            )
            assert confirmed.status_code == 303, "the file is not sent"
            assert "sent=" in confirmed.headers["location"]
        arrived = mail.deliver()
        assert [one.address for one in arrived] == [outside], arrived
