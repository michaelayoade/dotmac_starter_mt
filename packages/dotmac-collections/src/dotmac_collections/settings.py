"""Chasing overdue invoices: which steps exist, on which days, and the stop.

Days count from the due date in the company's days; a step falling on a day off
moves to a working day. An empty list of days means the step does not exist.
The stop comes the days of grace of the account's terms after the due date
(``postpaid_grace``), always after a warning at least one day before: the warning
moves earlier, down to the due day, and then the stop moves a day later.
Everything is off until an organisation turns it on."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.notice_road import notice_state
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
)

_DOMAIN: Final = SettingDomain("collections")


def _switch(key: str, default: bool, label: str) -> SettingSpec[bool]:
    return SettingSpec(
        domain=_DOMAIN,
        key=key,
        value_type=SettingValueType("boolean"),
        default=default,
        label=label,
    )


def _days(key: str, default: str, label: str) -> SettingSpec[str]:
    return SettingSpec(
        domain=_DOMAIN,
        key=key,
        value_type=SettingValueType("string"),
        default=default,
        label=label,
    )


ON: Final = _switch("chasing.on", False, "Chase overdue invoices")
DAYS_BEFORE: Final = _days(
    "chasing.days_before", "7,1", "Remind this many days before the due date"
)
ON_DUE_DAY: Final = _switch("chasing.on_due_day", True, "Remind on the due date")
DAYS_AFTER: Final = _days(
    "chasing.days_after", "1", "Remind this many days after the due date"
)
DAYS_BETWEEN: Final[SettingSpec[int]] = SettingSpec(
    domain=_DOMAIN,
    key="chasing.days_between",
    value_type=SettingValueType("integer"),
    default=1,
    min_value=1,
    max_value=30,
    label="Days between two reminders to one customer",
)
WARNING_DAYS: Final = _days(
    "chasing.warning_days", "5", "Warn of the stop this many days after the due date"
)


#: A stop takes a customer's service away. Still open before it may be offered:
#: the written cases run on a real database, and the owner's yes. A company then
#: also needs days of grace on its accounts' terms, its working calendar, a
#: sending connection and the warning message switched on.
#: Open: D-537, D-563, D-564, D-567, D-568, the database cases.
STOPS_READY: Final = False
_OPEN_POINTS: Final = (
    "Stops can't be switched on yet: their cases are not run on a database and "
    "the owner has not said yes. A company will also need days of grace on its "
    "account terms, its calendar, a sending connection and the warning message on."
)


def _may_stop(db: Any, tenant_id: UUID | None, value: object) -> None:
    """Switching stops on is refused while a warning could not be followed."""
    if not value:
        return
    if not STOPS_READY:
        raise ValueError(_OPEN_POINTS)
    if tenant_id is None:
        raise ValueError(
            "Stops can't be switched on for every organisation at once: each "
            "switches them on for itself."
        )
    if notice_state(db, tenant_id, "collections.warning", "probe") != "unknown":
        raise ValueError(
            "Stops can't be switched on: nothing here can say whether a warning "
            "arrived. Add the messages module first."
        )


STOP_ON: Final = replace(
    _switch("chasing.stop_on", False, "Stop service for non-payment"),
    write_check=_may_stop,
)
STOP_WORKING_DAYS_ONLY: Final = _switch(
    "chasing.stop_working_days_only",
    True,
    "No stop on a day off or outside working hours",
)
STOP_WHEN_NOT_REACHED: Final = _switch(
    "chasing.stop_when_not_reached", False, "Stop even when no warning could be sent"
)

STOP_WAITS_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=_DOMAIN,
    key="chasing.stop_waits_days",
    value_type=SettingValueType("integer"),
    default=2,
    min_value=0,
    max_value=2,
    label="Days a stop waits, once, while the provider says a payment is under way",
)
SLIP_WAITS_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=_DOMAIN,
    key="chasing.slip_waits_days",
    value_type=SettingValueType("integer"),
    default=3,
    min_value=0,
    max_value=30,
    label="Days a stop waits for a transfer slip nobody has looked at (0: none)",
)
UNDER_WAY_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=_DOMAIN,
    key="chasing.under_way_days",
    value_type=SettingValueType("integer"),
    default=7,
    min_value=1,
    max_value=90,
    label="Days a payment the provider has counts as on its way",
)
HOW_TO_PAY: Final = _days(
    "chasing.how_to_pay",
    "Please pay from your account online, or contact us, quoting the invoice "
    "number.",
    "How to pay, as messages about unpaid invoices say it",
)

HOURS_AFTER_RESTORE: Final[SettingSpec[int]] = SettingSpec(
    domain=_DOMAIN,
    key="chasing.hours_after_restore",
    value_type=SettingValueType("integer"),
    default=24,
    min_value=24,
    max_value=168,
    label="Hours after a confirmed restore before anything is called missed",
)


SPECS: Final = (
    ON,
    DAYS_BEFORE,
    ON_DUE_DAY,
    DAYS_AFTER,
    DAYS_BETWEEN,
    WARNING_DAYS,
    STOP_ON,
    STOP_WORKING_DAYS_ONLY,
    STOP_WHEN_NOT_REACHED,
    STOP_WAITS_DAYS,
    SLIP_WAITS_DAYS,
    UNDER_WAY_DAYS,
    HOW_TO_PAY,
    HOURS_AFTER_RESTORE,
)
GRACE_DAYS: Final = SettingSpec(
    domain=_DOMAIN,
    key="arrangement_grace_days",
    value_type=SettingValueType("integer"),
    default=3,
    min_value=0,
    max_value=90,
    label="Days a part of an arrangement may be late",
)
ON_MISSED: Final = SettingSpec(
    domain=_DOMAIN,
    key="arrangement_on_missed",
    value_type=SettingValueType("string"),
    default="end",
    allowed={"end", "keep"},
    label="A missed part ends the arrangement (end) or leaves it (keep)",
)
PAUSES_WARNINGS: Final = SettingSpec(
    domain=_DOMAIN,
    key="arrangement_pauses_warnings",
    value_type=SettingValueType("boolean"),
    default=True,
    label="Warnings pause while an arrangement is kept",
)
#: Payment arrangements, a section of their own on the settings page.
ARRANGEMENT_SPECS: Final = (GRACE_DAYS, ON_MISSED, PAUSES_WARNINGS)
register_specs([*SPECS, *ARRANGEMENT_SPECS])
