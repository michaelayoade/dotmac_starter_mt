"""Which company calendar ticket deadlines count with. The app calls `install`
where it composes ticket flows."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.work_calendar import AROUND_THE_CLOCK, WorkCalendar, calendar_for
from dotmac_response_obligations import install_calendar
from sqlalchemy.orm import Session

DOMAIN = SettingDomain("support_flows")
CALENDAR: SettingSpec[Any] = SettingSpec(
    domain=DOMAIN,
    key="ticket_calendar",
    value_type=SettingValueType("string"),
    default=AROUND_THE_CLOCK,
    label="Calendar for ticket deadlines",
    description="always: every hour counts. Empty: the company's default.",
)
register_specs([CALENDAR])


def _calendar(db: Session, tenant_id: UUID) -> WorkCalendar:
    code = str(resolve(db, CALENDAR, tenant_id=tenant_id) or "").strip()
    return calendar_for(db, tenant_id, code)


def hours_between(
    db: Session, tenant_id: UUID, since: datetime, until: datetime
) -> float:
    """By the calendar ticket deadlines count with."""
    return _calendar(db, tenant_id).hours_between(since, until)


def install() -> None:
    install_calendar(_calendar)


__all__ = ["CALENDAR", "DOMAIN", "hours_between", "install"]
