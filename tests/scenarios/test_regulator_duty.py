"""Filing with a regulator. A duty is set up with its rhythm and due day,
switched on, and its periods appear. Three walks: a file added by hand is looked
at and recorded as sent; the duty makes its file from a published layout with
complaints or subscriber figures and sends it; and the figures are read, made
into a file by a layout, looked at, recorded as sent, the period done only with
the filing's reference and proof.

The duty's own file needs build/duty-files-2 (dd22340a0) joined.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from dotmac_compliance_reporting.calendar import fill_periods
from dotmac_compliance_reporting.models import DutyPeriod, SentFile
from dotmac_files import cleanup
from dotmac_files.local_disk import LocalDiskStorageProvider
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.doctype_resource import keep_staff_file
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.report_declarations import ReportShape
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.web_surfaces import STAFF
from dotmac_reporting import exports, layouts, layouts_web
from dotmac_reporting.access import viewer_of
from dotmac_reporting.errors import ReportingRefused
from dotmac_reporting.figures import run_report
from dotmac_reporting.models import ExportRecord
from dotmac_reporting.platform import LoggedEvents
from dotmac_reporting.web import _caller
from dotmac_ticketing.models import TenantTicket
from sqlalchemy import select
from starlette.requests import Request

from app.example.main import app
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.signed_in import not_drawn
from tests.scenarios.test_file_bytes_and_bin import PAPER

_DATA = "compliance_reporting.regulator_figures"
_EXAMPLE = "compliance_reporting.regulator_return"
_OFFICER = ("officer", "admin")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J64")
def test_a_duty_gets_its_periods(cast: Cast, tmp_path: Path) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    # two months back, so that a period has ended
    first = (today.replace(day=1) - timedelta(days=32)).replace(day=1).isoformat()
    code = f"W{held.run[:6]}".upper()
    rights = frozenset(
        {"compliance_reporting.duties.read", "compliance_reporting.calendar.manage"}
    )
    spec = kind("duty").kind.declared.spec
    # hired: the calendar names the role "admin", which the pack makes
    with cast.acting(*_OFFICER) as ctx:
        run_action(
            ctx,
            spec,
            "new",
            "",
            {"short_code": code, "duty_name": "Quarterly return", "authority": "NCC"},
            None,
            key=f"{key}:new",
        )
        found = ctx.db.scalars(
            select(kind("duty").model.id).where(kind("duty").model.code == code)
        ).one()
        held.ids["duty"] = str(found)
    for step, values in (
        ("calendar", {"every": "monthly", "first_period": first, "role": "admin"}),
        (
            "term",
            {
                "applies_from": first,
                "due_day": "21",
                "months_after": "1",
                "working_days": "0",
                "day_off": "before",
            },
        ),
        ("switch", {"on": "yes"}),
    ):
        with cast.acting(*_OFFICER) as ctx:
            act(ctx, held, f"{key}:{step}", "duty", "duty", step, values=values)
    with cast.acting(*_OFFICER) as ctx:
        assert fill_periods(ctx.db, tenant_id=ctx.tenant_id, today=today) >= 1
        assert fill_periods(ctx.db, tenant_id=ctx.tenant_id, today=today) == 0, "twice"

    # what is sent for an ended month: added, looked at, recorded as sent. The
    # files are kept in a folder of the walk; a person's upload is stood in by
    # the road the program's own files take, with the same rules
    sender = rights | {
        "compliance_reporting.periods.read",
        "compliance_reporting.sent.read",
        "compliance_reporting.calendar.do",
    }
    provider = LocalDiskStorageProvider(tmp_path)
    with planted(cleanup, "_PROVIDERS", {provider.code: provider}):
        with cast.staff("officer", sender) as ctx:
            period = ctx.db.scalars(
                select(DutyPeriod.id)
                .where(
                    DutyPeriod.obligation_id == UUID(held.ids["duty"]),
                    DutyPeriod.period_end < today,
                )
                .order_by(DutyPeriod.period_end)
                .limit(1)
            ).one()
        with cast.staff("officer", sender) as ctx:
            carry_out(ctx, DutyPeriod, "send_file", period, key=f"{key}:file")
        with cast.staff("officer", sender) as ctx:
            sent = ctx.db.scalars(
                select(SentFile.id).where(SentFile.period_id == period)
            ).one()
            keep_staff_file(ctx, kind("sent_file"), sent, PAPER, f"{code}.pdf")
        with cast.staff("officer", sender) as ctx:
            carry_out(ctx, SentFile, "look", sent, key=f"{key}:look")
        with cast.staff("officer", sender) as ctx:
            carry_out(
                ctx,
                SentFile,
                "send",
                sent,
                key=f"{key}:send",
                values={
                    "on_date": today.isoformat(),
                    "by_means": "By hand, to the regulator's desk",
                },
            )
        with cast.staff("officer", sender) as ctx:
            row = ctx.db.get(SentFile, sent, populate_existing=True)
            assert str(row.status) == "sent" and row.sent_how, "no record of it"
            done = ctx.db.get(DutyPeriod, period, populate_existing=True)
            assert str(done.status) != "open", "the period is still open"


#: The two examples the modules offer, to be copied and made the company's own.
_RETURNS = (
    ("subscriptions.subscriber_return", "subscriptions.subscribers_by_place"),
    ("ticketing.complaint_return", "ticketing.complaints"),
)
_TO = "returns@example.com"


def _press(ctx: Any, handler: Any, form: dict[str, str]) -> Any:
    """One press on the layouts pages, by the page's own handler. Its guard asks
    for the right to make layouts; the page is not drawn, what it is given comes
    back."""
    assert layouts.MANAGE in ctx.permissions, "not allowed to make layouts"
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "scheme": "https",
            "server": ("walk.invalid", 443),
            "path": "/reports/layouts",
            "root_path": "",
            "query_string": b"",
            "headers": [],
            "app": app,
            "router": app.router,
        }
    )
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    party = ctx.db.get(Party, ctx.actor.id)

    with planted(layouts_web, "render", not_drawn):
        caller = _caller(request, ctx.db, tenant, party)
        return handler(form=form, caller=caller)


def _published(cast: Cast, example: str, data: str, code: str) -> None:
    """Copied from the example, previewed and published by the administrator."""
    with cast.acting("the administrator", "admin") as ctx:
        copied = _press(
            ctx,
            layouts_web.layout_copy,
            {"example": example, "code": code, "name": f"Return {code}"},
        )
        assert copied.status_code == 303, "the example was not copied"
    with cast.acting("the administrator", "admin") as ctx:
        tenant = ctx.db.get(Tenant, ctx.tenant_id)
        viewer = viewer_of(ctx.db, tenant, ctx.db.get(Party, ctx.actor.id))
        draft = layouts.get_layout(
            ctx.db, scope=TenantScope(ctx.tenant_id), viewer=viewer, code=code
        ).draft
        form = {
            "code": code,
            "name": f"Return {code}",
            "data": data,
            "file_type": draft["file_type"],
            "heading": "true",
            "existing": "true",
            "preview": "true",
        }
        for at, column in enumerate(draft["columns"]):
            form[f"col-{at}-name"] = column["heading"]
            form[f"col-{at}-choice"] = column["sources"][0]["field"]
        shown = _press(ctx, layouts_web.layout_save, form)
        previewed = shown.context["previewed"]
        assert previewed, "no preview to publish from"
        done = _press(
            ctx, layouts_web.layout_publish, {"code": code, "previewed": previewed}
        )
        assert done.status_code == 303, "not published"


@pytest.mark.journey("J64")
def test_the_duty_makes_its_file_and_sends_it(
    cast: Cast, database: dict[str, str], tmp_path: Path
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    monday = today - timedelta(days=today.weekday())
    # the Monday after this week: when the week's file is due
    after = timedelta(days=7 - today.weekday())

    # a subscriber, and a complaint of theirs
    invoiced(cast, held, key)
    with cast.acting("support lead", "supervisor") as ctx:
        make(
            ctx,
            held,
            f"{key}:class",
            "class",
            "ticket_complaint_class",
            given={"code": f"c{held.run[:6]}", "name": "Slow", "group_code": "made"},
        )
    with cast.acting("the desk", "agent") as ctx:
        make(
            ctx,
            held,
            f"{key}:ticket",
            "ticket",
            "ticket",
            given={
                "title": "Slow since Monday",
                "description": "The line is slow",
                "customer": held.ids["customer"],
            },
        )
    with cast.acting("the desk", "agent") as ctx:
        carry_out(
            ctx,
            TenantTicket,
            "complaint_class",
            UUID(held.ids["ticket"]),
            key=f"{key}:classed",
            values={"complaint": held.ids["class"]},
        )

    provider = LocalDiskStorageProvider(tmp_path)
    ports = exports.ExportPorts(
        provider,
        events=LoggedEvents(),
        snapshot=lambda tenant_id: tenant_session(cast.engine, tenant_id),
    )
    with (
        planted(cleanup, "_PROVIDERS", {provider.code: provider}),
        planted(exports, "_PORTS", ports),
        mail_server(cast, database) as mail,
    ):
        duties: list[str] = []
        for number, (example, data) in enumerate(_RETURNS):
            code = f"r{number}-{held.run[:8]}"
            _published(cast, example, data, code)
            duty = f"duty{number}"
            short = f"R{number}{held.run[:5]}".upper()
            with cast.acting("the administrator", "admin") as ctx:
                run_action(
                    ctx,
                    kind("duty").kind.declared.spec,
                    "new",
                    "",
                    {"short_code": short, "duty_name": short, "authority": "NCC"},
                    None,
                    key=f"{key}:{duty}:new",
                )
                model = kind("duty").model
                held.ids[duty] = str(
                    ctx.db.scalars(select(model.id).where(model.code == short)).one()
                )
            for step, values in (
                ("calendar", {"every": "weekly", "first_period": monday.isoformat()}),
                (
                    "term",
                    {
                        "applies_from": monday.isoformat(),
                        "event_days": "7",
                        "day_off": "unchanged",
                    },
                ),
                (
                    "file",
                    {
                        "source": f"{code} {data}",
                        "address": _TO,
                        "made_after": "0",
                        "by_itself": "1",
                    },
                ),
                ("switch", {"on": "yes"}),
            ):
                if step == "calendar":
                    values = {**values, "role": "admin"}
                with cast.acting("the administrator", "admin") as ctx:
                    act(
                        ctx,
                        held,
                        f"{key}:{duty}:{step}",
                        duty,
                        "duty",
                        step,
                        values=values,
                    )
            duties.append(duty)

        # the program's own jobs: the periods, a first run, then the week is over
        cast.run_job("compliance_reporting", "fill_periods")
        cast.run_job("compliance_reporting", "duty_files")
        cast.run_job("compliance_reporting", "duty_files", later=after)
        arrived = [letter for letter in mail.deliver() if letter.address == _TO]
        assert len(arrived) == len(duties), "not every return went"
        cast.run_job("compliance_reporting", "duty_files", later=after)

        with cast.acting("the administrator", "admin") as ctx:
            for duty in duties:
                period, row = ctx.db.execute(
                    select(DutyPeriod, SentFile)
                    .join(SentFile, SentFile.period_id == DutyPeriod.id)
                    .where(DutyPeriod.obligation_id == UUID(held.ids[duty]))
                ).one()
                assert str(row.status) == "sent" and row.sent_how, "no record of it"
                assert str(period.status) != "open", "the period is still open"
            for _example, data in _RETURNS:
                lines = ctx.db.scalars(
                    select(ExportRecord.row_count).where(
                        ExportRecord.dataset_code == data
                    )
                ).one()
                assert lines >= 1, f"the file of {data} holds nothing"


@pytest.mark.journey("J64")
def test_a_return_is_filed_with_proof(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    last = today.replace(day=1) - timedelta(days=1)
    first = last.replace(day=1)
    code = f"W{held.run[:6]}".upper()

    spec = kind("duty").kind.declared.spec
    with cast.acting(*_OFFICER) as ctx:
        run_action(
            ctx,
            spec,
            "new",
            "",
            {"short_code": code, "duty_name": "Monthly return", "authority": "NCC"},
            None,
            key=f"{key}:new",
        )
        found = ctx.db.scalars(
            select(kind("duty").model.id).where(kind("duty").model.code == code)
        ).one()
        held.ids["duty"] = str(found)
    for step, values in (
        (
            "calendar",
            {"every": "monthly", "first_period": first.isoformat(), "role": "admin"},
        ),
        (
            "term",
            {
                "applies_from": first.isoformat(),
                "due_day": "21",
                "months_after": "1",
                "working_days": "0",
                "day_off": "before",
            },
        ),
        ("proof", {"needed": "yes"}),
        ("switch", {"on": "yes"}),
    ):
        with cast.acting(*_OFFICER) as ctx:
            act(ctx, held, f"{key}:{step}", "duty", "duty", step, values=values)
    with cast.acting(*_OFFICER) as ctx:
        assert fill_periods(ctx.db, tenant_id=ctx.tenant_id, today=today) >= 1
        assert fill_periods(ctx.db, tenant_id=ctx.tenant_id, today=today) == 0, "twice"
        held.ids["period"] = str(
            ctx.db.scalars(
                select(DutyPeriod.id).where(
                    DutyPeriod.obligation_id == UUID(held.ids["duty"]),
                    DutyPeriod.period_start == first,
                )
            ).one()
        )

    # the figures, on screen: each one said, none an unexplained blank
    with (
        cast.acting(*_OFFICER) as ctx,
    ):
        scope = TenantScope(ctx.tenant_id)
        viewer = Viewer(UUID(ctx.actor_id), ctx.can, STAFF)
        shape = ReportShape(_DATA, columns=("figure", "part", "value", "left_out"))

        def figures(period: tuple[Any, Any]) -> Any:
            return run_report(
                ctx.db,
                scope=scope,
                viewer=viewer,
                shape=shape,
                now=ctx.now,
                period=period,
            )

        rows = figures((first, last)).rows
        assert len({row[0] for row in rows}) == 11, rows
        assert not [r for r in rows if "no such figure" in str(r[3])], rows
        assert not [r for r in rows if not str(r[2]) and not str(r[3])], rows
        with pytest.raises(ReportingRefused):
            figures((first, today))

    # the layout: the ready one, copied, looked at, published
    layout = f"walk-{held.run[:8]}"
    with (
        cast.acting(*_OFFICER) as ctx,
    ):
        scope = TenantScope(ctx.tenant_id)
        viewer = Viewer(UUID(ctx.actor_id), ctx.can, STAFF)
        layouts.copy_example(
            ctx.db,
            scope=scope,
            viewer=viewer,
            example=_EXAMPLE,
            code=layout,
            name="Walk return",
        )
        _, seen = layouts.preview(ctx.db, scope=scope, viewer=viewer, code=layout)
        layouts.publish(
            ctx.db,
            scope=scope,
            viewer=viewer,
            code=layout,
            previewed=seen,
            now=ctx.now,
        )

    # the file, on the period's sending
    with (
        cast.acting(*_OFFICER) as ctx,
    ):
        act(ctx, held, f"{key}:prepare", "period", "duty_period", "send_file")
        made = layouts.make_file(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            viewer=Viewer(UUID(ctx.actor_id), ctx.can, STAFF),
            code=layout,
            version=1,
            dataset_code=_DATA,
            snapshot=lambda: exports.snapshot(ctx.tenant_id),
            now=ctx.now,
            period_start=first,
            period_end=last,
        )
        row = ctx.db.scalars(
            select(SentFile).where(SentFile.period_id == UUID(held.ids["period"]))
        ).one()
        held.ids["sent"] = str(row.id)
        keep_staff_file(
            ctx, kind("sent_file"), row.id, made.result.body, made.result.filename
        )

    with cast.acting(*_OFFICER) as ctx:
        act(ctx, held, f"{key}:look", "sent", "sent_file", "look")
    # not before it is recorded as sent
    with cast.acting(*_OFFICER) as ctx, pytest.raises(ActionRefused) as early:
        act(
            ctx,
            held,
            f"{key}:early",
            "period",
            "duty_period",
            "done",
            values={"evidence": "REF-1"},
        )
    assert early.value.word is not None
    assert early.value.word.default == "record the file as sent first"
    with cast.acting(*_OFFICER) as ctx:
        act(
            ctx,
            held,
            f"{key}:send",
            "sent",
            "sent_file",
            "send",
            values={"on_date": today.isoformat(), "by_means": "the NCC portal"},
        )
    with cast.acting(*_OFFICER) as ctx:
        period = ctx.db.get(DutyPeriod, UUID(held.ids["period"]))
        assert period is not None and period.status == "open", "done without proof"
    # nor without the proof on what was sent
    with cast.acting(*_OFFICER) as ctx, pytest.raises(ActionRefused) as noproof:
        act(
            ctx,
            held,
            f"{key}:noproof",
            "period",
            "duty_period",
            "done",
            values={"evidence": "REF-1"},
        )
    assert noproof.value.word is not None
    assert noproof.value.word.default == (
        "add the proof of filing to what was sent first"
    )
    with cast.acting(*_OFFICER) as ctx:
        keep_staff_file(
            ctx,
            kind("sent_file"),
            UUID(held.ids["sent"]),
            b"%PDF-1.4\n%made-up receipt\nstartxref\n0\n%%EOF\n",
            "receipt.pdf",
        )
    with cast.acting(*_OFFICER) as ctx:
        act(
            ctx,
            held,
            f"{key}:done",
            "period",
            "duty_period",
            "done",
            values={"evidence": "REF-1"},
        )
    with cast.acting(*_OFFICER) as ctx:
        period = ctx.db.get(DutyPeriod, UUID(held.ids["period"]))
        assert period is not None and period.status == "done"
