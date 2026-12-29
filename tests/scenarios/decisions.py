"""The decision in which a day of four roles ends. Somebody else prepares the
record; the one who decides holds a real grant of Staff and the role, so that
whatever asks the database who may, finds them. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from cryptography.fernet import Fernet
from dotmac_accounting.contracts import JournalStatus
from dotmac_accounting.models import JournalEntry
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.permissions import active_permissions
from dotmac_kernel.testing.commands import tenant_session
from dotmac_network_control import desired, sending
from dotmac_network_control.models import ChangeStatus, DeviceChange
from dotmac_people import work
from dotmac_people.records import Cause, LeaveRequest, LeaveStatus
from dotmac_projects.definitions import TimeEntry
from sqlalchemy.orm import Session

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, reached_at
from tests.scenarios.roles import LEAVE_DESK, SETUP, of

_ROUTER_ROW = "router_row:ppp_profile:basic"


def _everything() -> frozenset[str]:
    return frozenset(active_permissions().codes())


def _journal_is_approved(cast: Cast, held: Held, key: str) -> None:
    with cast.staff("second setting up", SETUP | _everything()) as ctx:
        open_books(ctx, held, f"{key}:books")
        cost = open_account(ctx, held, "expense", "cost")
        owed = open_account(ctx, held, "accrued", "owed")
    with cast.staff("second setting up", _everything()) as ctx:
        make(
            ctx,
            held,
            f"{key}:journal",
            "waiting",
            "journal",
            given={
                "posting_date": ctx.now.date().isoformat(),
                "description": "Made-up accrual",
                "currency_code": "NGN",
            },
            lines={
                "journal_line": [
                    {"account_id": cost, "debit": "40.00", "credit": ""},
                    {"account_id": owed, "debit": "", "credit": "40.00"},
                ]
            },
        )
        act(ctx, held, f"{key}:send", "waiting", "journal", "send_in")
    record = UUID(held.ids["waiting"])
    with cast.acting("second deciding", "head_of_finance") as ctx:
        carry_out(ctx, JournalEntry, "approve", record, key=f"{key}:approve")
    with cast.acting("second deciding", "head_of_finance") as ctx:
        row = ctx.db.get(JournalEntry, record, populate_existing=True)
        assert row is not None and row.status == JournalStatus.APPROVED


def _next_weekday(day: date) -> date:
    while day.weekday() > 4:
        day += timedelta(days=1)
    return day


def _leave_is_approved(cast: Cast, held: Held, key: str) -> None:
    person = cast.person("second worker")
    day = _next_weekday(datetime.now(UTC).date() + timedelta(days=1))
    desk = of(LEAVE_DESK) | _everything()
    with cast.staff("second setting up", desk) as ctx:
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={
                "contact": reached_at(ctx, person),
                "use_them": "on",
                "joined_on": ctx.now.date().isoformat(),
            },
        )
        make(
            ctx,
            held,
            f"{key}:leave_type",
            "leave_type",
            "leave_type",
            given={"code": f"AL{held.run[:5]}", "name": "Annual leave"},
        )
    with cast.staff("second setting up", desk) as ctx:
        who: dict[str, Any] = {
            "tenant_id": ctx.tenant_id,
            "employee_id": UUID(held.ids["employee"]),
            "leave_type_id": UUID(held.ids["leave_type"]),
        }
        work.move_days(
            ctx.db,
            actor=UUID(ctx.actor_id),
            year=day.year,
            days=Decimal(10),
            cause=Cause.GRANT,
            **who,
        )
        asked = work.ask_leave(ctx.db, actor=person, first=day, last=day, **who)
        record = asked.id
    with cast.acting("second deciding", "hr_manager") as ctx:
        carry_out(ctx, LeaveRequest, "approve", record, key=f"{key}:approve")
    with cast.acting("second deciding", "hr_manager") as ctx:
        row = ctx.db.get(LeaveRequest, record, populate_existing=True)
        assert row is not None and row.status == LeaveStatus.APPROVED


def _time_is_approved(cast: Cast, held: Held, key: str) -> None:
    lead = cast.person("second deciding")
    worker = cast.person("second setting up")
    with cast.staff("second setting up", _everything()) as ctx:
        make(
            ctx,
            held,
            f"{key}:project",
            "project",
            "project",
            given={
                "code": f"P{held.run[:6]}",
                "name": "Made-up move",
                "owner_id": str(lead),
                "template_id": "",
                "project_type_id": "",
                "customer_id": "",
                "about_id": "",
            },
        )
        act(ctx, held, f"{key}:start", "project", "project", "start")
    with cast.staff("second setting up", _everything()) as ctx:
        make(
            ctx,
            held,
            f"{key}:task",
            "task",
            "task",
            given={
                "project_id": held.ids["project"],
                "assignee_id": str(worker),
                "parent_task_id": "",
                "title": "Pack the store",
            },
        )
        make(
            ctx,
            held,
            f"{key}:time",
            "time",
            "time_entry",
            given={
                "project_id": held.ids["project"],
                "task_id": held.ids["task"],
                "worked_on": ctx.now.date().isoformat(),
                "hours": "2",
            },
        )
    record = UUID(held.ids["time"])
    with cast.acting("second deciding", "team_lead") as ctx:
        carry_out(ctx, TimeEntry, "approve", record, key=f"{key}:approve")
    with cast.acting("second deciding", "team_lead") as ctx:
        row = ctx.db.get(TimeEntry, record, populate_existing=True)
        assert row is not None and row.status == "approved"


class _Answers:
    """A made-up router's answer to a look; nothing is sent to it."""

    def read(self, open_session, tenant_id, connection, capability_id, payload):  # type: ignore[no-untyped-def]
        return {
            "rows": [
                {
                    "key": "basic",
                    "ours": True,
                    "fields": {".id": "*1", "rate": "1M"},
                }
            ]
        }


def _device_change_is_approved(cast: Cast, held: Held, key: str) -> None:
    with pytest.MonkeyPatch.context() as env:
        env.setenv("SETTINGS_ENCRYPTION_KEY", Fernet.generate_key().decode())
        _plan_and_approve(cast, held, key)


def _plan_and_approve(cast: Cast, held: Held, key: str) -> None:
    with cast.staff("second setting up", _everything()) as ctx:
        tenant = ctx.tenant_id
        sending.policy_made(ctx.db, tenant, "edge routers").mode = "all"
        ctx.db.flush()
        access = desired.attach(
            ctx.db,
            tenant_id=tenant,
            device_ref=f"walk-{held.run[:8]}",
            device_type="routeros",
            connection="edge routers",
            address="192.0.2.10",
        )
        section = desired.set_wanted(
            ctx.db,
            tenant_id=tenant,
            access_id=access,
            section=_ROUTER_ROW,
            wanted={"values": {"rate": "2M"}},
            writer="network_control",
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )

    @contextmanager
    def opened() -> Iterator[Session]:
        with tenant_session(cast.engine, cast.organisation) as db:
            yield db

    assert desired.look(
        opened, _Answers(), cast.organisation, section, datetime.now(UTC)
    )
    # asked by one who may only ask
    with cast.acting("second asking", "network_operator") as ctx:
        asked = save(
            ctx,
            kind("device_change"),
            None,
            {"section_id": str(section)},
            {},
            None,
            key=f"{key}:plan",
        )
    record = UUID(str(asked))
    with cast.acting("second deciding", "network_manager") as ctx:
        carry_out(ctx, DeviceChange, "approve", record, key=f"{key}:approve")
    with cast.acting("second deciding", "network_manager") as ctx:
        row = ctx.db.get(DeviceChange, record, populate_existing=True)
        assert row is not None and row.state == ChangeStatus.APPROVED


DECISIONS: dict[str, Callable[[Cast, Held, str], None]] = {
    "head_of_finance": _journal_is_approved,
    "hr_manager": _leave_is_approved,
    "team_lead": _time_is_approved,
    "network_manager": _device_change_is_approved,
}
