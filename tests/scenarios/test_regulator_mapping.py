"""Complaints go to the regulator under its own categories. A kind is mapped from
a day, the holder is reminded before the date, and when the week has ended the
duty makes its file of the figures and sends it: one complaint under the
regulator's category, the other on its own line "not mapped". A mapping a filed
return used is then not changed. Written new, not run.

The first administrator does the duty's part: by the pack, no other one may both
set up duties and read complaints, and the file is made with the rights of who
set it.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from dotmac_compliance_reporting.models import DutyPeriod, SentFile
from dotmac_compliance_reporting.sending import DUTY_DUE
from dotmac_files import cleanup
from dotmac_files.local_disk import LocalDiskStorageProvider
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.list_action import run_action
from dotmac_kernel.report_declarations import ReportShape
from dotmac_kernel.testing.commands import planted, refused_saying, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.web_surfaces import STAFF
from dotmac_reporting import exports
from dotmac_reporting.figures import run_report
from dotmac_reporting.platform import LoggedEvents
from dotmac_template_studio import mine
from dotmac_ticketing.models import TenantTicket
from sqlalchemy import select

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.test_regulator_duty import _published

_DATA = "compliance_reporting.regulator_figures"
_EXAMPLE = "compliance_reporting.regulator_return"
_BOSS = ("first administrator", "staff")
_TO = "returns@example.com"
_THEIRS = "Quality of service"
_RECEIVED = "Complaints received"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _sent_bytes(folder: Path) -> str:
    """Everything kept in the walk's file store, a zipped sheet opened."""
    said: list[bytes] = []
    for path in folder.rglob("*"):
        if not path.is_file():
            continue
        content = path.read_bytes()
        if content.startswith(b"PK"):
            with zipfile.ZipFile(io.BytesIO(content)) as sheet:
                said += [sheet.read(name) for name in sheet.namelist()]
        else:
            said.append(content)
    return b"\n".join(said).decode(errors="ignore")


@pytest.mark.journey("J64")
def test_complaints_are_filed_under_the_regulators_categories(
    cast: Cast, database: dict[str, str], tmp_path: Path
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    monday = today - timedelta(days=today.weekday())
    sunday = monday + timedelta(days=6)
    after = timedelta(days=7 - today.weekday())

    invoiced(cast, held, key)
    for name, said in (("slow", "Slow"), ("billing", "Billing")):
        with cast.acting("support lead", "supervisor") as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "ticket_complaint_class",
                given={
                    "code": f"{name[0]}{held.run[:6]}",
                    "name": said,
                    "group_code": "made",
                },
            )
        with cast.acting("the desk", "agent") as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}:ticket",
                f"{name} ticket",
                "ticket",
                given={
                    "title": f"{said} since Monday",
                    "description": "A complaint",
                    "customer": held.ids["customer"],
                },
            )
        with cast.acting("the desk", "agent") as ctx:
            carry_out(
                ctx,
                TenantTicket,
                "complaint_class",
                UUID(held.ids[f"{name} ticket"]),
                key=f"{key}:{name}:classed",
                values={"complaint": held.ids[name]},
            )

    def mapping(press: str) -> None:
        with cast.acting(*_BOSS) as ctx:
            make(
                ctx,
                held,
                f"{key}:{press}",
                press,
                "regulator_category",
                given={
                    "from_day": monday.isoformat(),
                    "ours": "Slow" if press == "mapped" else "Billing",
                    "theirs": _THEIRS,
                },
            )

    provider = LocalDiskStorageProvider(tmp_path)
    ports = exports.ExportPorts(
        provider,
        events=LoggedEvents(),
        snapshot=lambda tenant_id: tenant_session(cast.engine, tenant_id),
    )
    layout = f"reg-{held.run[:8]}"
    short = f"Q{held.run[:6]}".upper()
    with (
        planted(cleanup, "_PROVIDERS", {provider.code: provider}),
        planted(exports, "_PORTS", ports),
        mail_server(cast, database) as mail,
    ):
        # 1. the mapping, the layout and the duty that sends by itself
        mapping("mapped")
        _published(cast, _EXAMPLE, _DATA, layout)
        with cast.acting(*_BOSS) as ctx:
            run_action(
                ctx,
                kind("duty").kind.declared.spec,
                "new",
                "",
                {"short_code": short, "duty_name": short, "authority": "NCC"},
                None,
                key=f"{key}:duty:new",
            )
            model = kind("duty").model
            held.ids["duty"] = str(
                ctx.db.scalars(select(model.id).where(model.code == short)).one()
            )
        for step, values in (
            (
                "calendar",
                {
                    "every": "weekly",
                    "first_period": monday.isoformat(),
                    "role": "admin",
                },
            ),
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
                    "source": f"{layout} {_DATA}",
                    "address": _TO,
                    "made_after": "0",
                    "by_itself": "1",
                },
            ),
            ("switch", {"on": "yes"}),
        ):
            with cast.acting(*_BOSS) as ctx:
                act(ctx, held, f"{key}:{step}", "duty", "duty", step, values=values)

        # 2. reminded before the date, once
        cast.run_job("compliance_reporting", "fill_periods")
        admin = cast.hired("the administrator", "admin")
        with cast.acting(*_BOSS) as ctx:
            due = ctx.db.scalars(
                select(DutyPeriod.due_on).where(
                    DutyPeriod.obligation_id == UUID(held.ids["duty"]),
                    DutyPeriod.period_start == monday,
                )
            ).one()
        days = (due - today).days
        pick = max(one for one in (14, 7, 1, 0) if one <= days)
        for _turn in (1, 2):
            cast.run_job(
                "compliance_reporting",
                "duty_notices",
                later=timedelta(days=days - pick),
            )
        with cast.acting("the administrator", "admin") as ctx:
            codes = [
                one.notice_code
                for one in mine.messages_of(ctx.db, ctx.tenant_id, admin)
            ]
        assert codes.count(DUTY_DUE.code) == 1, f"reminded: {codes}"

        # 3. the week is over: the figures on screen
        with cast.acting(*_BOSS) as ctx:
            rows = run_report(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                viewer=Viewer(UUID(ctx.actor_id), ctx.can, STAFF),
                shape=ReportShape(
                    _DATA, columns=("figure", "part", "value", "left_out")
                ),
                now=ctx.now + after,
                period=(monday, sunday),
            ).rows
        received = {row[1]: Decimal(str(row[2])) for row in rows if row[0] == _RECEIVED}
        assert received == {_THEIRS: 1, "not mapped": 1}, rows

        # 4. the file is made and sent by itself, and says the same
        mail.deliver()
        cast.run_job("compliance_reporting", "duty_files")
        cast.run_job("compliance_reporting", "duty_files", later=after)
        arrived = [one for one in mail.deliver() if one.address == _TO]
        assert len(arrived) == 1, "the return did not go"
        with cast.acting(*_BOSS) as ctx:
            period, row = ctx.db.execute(
                select(DutyPeriod, SentFile)
                .join(SentFile, SentFile.period_id == DutyPeriod.id)
                .where(DutyPeriod.obligation_id == UUID(held.ids["duty"]))
            ).one()
            assert str(row.status) == "sent" and str(period.status) != "open"
        content = _sent_bytes(tmp_path)
        assert _THEIRS in content and "not mapped" in content, "not in the file"
        assert "Billing" in content, "the unmapped kind is not named"

        # 5. what that return used is not changed
        with refused_saying(
            "A return was already filed for a period this would apply to."
        ):
            mapping("late")
