"""Whether a login is drafted by itself, for which services, and its name."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve_value,
)
from sqlalchemy.orm import Session

_DOMAIN: Final = SettingDomain("network_access")

DRAFT_LOGIN: Final = SettingSpec(
    domain=_DOMAIN,
    key="login.draft",
    value_type=SettingValueType("boolean"),
    default=True,
    label="Make a login when a service is ordered",
)
LOGIN_KINDS: Final = SettingSpec(
    domain=_DOMAIN,
    key="login.service_kinds",
    value_type=SettingValueType("string"),
    default="",
    label="Kinds of service that need a login",
    description="The plan family's kind of service, comma between; empty: every one.",
)
LOGIN_NAME: Final = SettingSpec(
    domain=_DOMAIN,
    key="login.name_pattern",
    value_type=SettingValueType("string"),
    default="{service}",
    label="Name of a new login",
    description="{service} is the service number, {customer} the customer number.",
)
SAME_START: Final = SettingSpec(
    domain=_DOMAIN,
    key="sessions.same_start_seconds",
    value_type=SettingValueType("integer"),
    default=120,
    label="Seconds the worked-out start of a session may move",
    description="Decides which session a late report belongs to.",
    min_value=1,
    max_value=3600,
)
OVER_AFTER: Final = SettingSpec(
    domain=_DOMAIN,
    key="sessions.over_after_days",
    value_type=SettingValueType("integer"),
    default=3,
    label="A silent session is over after, days",
    description="It ends with what was read, marked as ended without a stop.",
    min_value=1,
    max_value=62,
)
#: For a customer who left: ended also where its server says nothing at all.
LEFT_OVER_AFTER: Final = SettingSpec(
    domain=_DOMAIN,
    key="sessions.left_over_after_days",
    value_type=SettingValueType("integer"),
    default=7,
    label="A session of a service that ended is over after silent days",
    description="Closed by the clock and marked as ended without a stop.",
    min_value=1,
    max_value=62,
)
UNMATCHED_DAYS: Final = SettingSpec(
    domain=_DOMAIN,
    key="sessions.unmatched_report_days",
    value_type=SettingValueType("integer"),
    default=7,
    label="App health counts reports of no session from the last, days",
    description="Only the line in App health; the list shows every kept report.",
    min_value=1,
    max_value=90,
)
COUNTING_GAP: Final = SettingSpec(
    domain=_DOMAIN,
    key="sessions.counting_gap_minutes",
    value_type=SettingValueType("integer"),
    default=60,
    label="After counting is moved, the new connection counts from, minutes",
    description="Nothing dated in between is counted, so clocks can't count twice.",
    min_value=5,
    max_value=1440,
)
register_specs(
    [
        DRAFT_LOGIN,
        LOGIN_KINDS,
        LOGIN_NAME,
        SAME_START,
        OVER_AFTER,
        LEFT_OVER_AFTER,
        UNMATCHED_DAYS,
        COUNTING_GAP,
    ]
)


def wanted(db: Session, tenant_id: object, kind: str) -> bool:
    on = resolve_value(
        db,
        _DOMAIN,
        DRAFT_LOGIN.key,
        tenant_id=tenant_id,  # type: ignore[arg-type]
    )
    if on in (False, "false", "0"):
        return False
    said = str(
        resolve_value(db, _DOMAIN, LOGIN_KINDS.key, tenant_id=tenant_id)  # type: ignore[arg-type]
        or ""
    )
    kinds = {word.strip().casefold() for word in said.split(",") if word.strip()}
    return not kinds or kind.casefold() in kinds


def same_start_seconds(db: Session, tenant_id: object) -> int:
    said = resolve_value(db, _DOMAIN, SAME_START.key, tenant_id=tenant_id)  # type: ignore[arg-type]
    return int(str(said or SAME_START.default))


def over_after_days(db: Session, tenant_id: object) -> int:
    said = resolve_value(db, _DOMAIN, OVER_AFTER.key, tenant_id=tenant_id)  # type: ignore[arg-type]
    return int(str(said or OVER_AFTER.default))


def counting_gap_minutes(db: Session, tenant_id: object) -> int:
    said = resolve_value(db, _DOMAIN, COUNTING_GAP.key, tenant_id=tenant_id)  # type: ignore[arg-type]
    return int(str(said or COUNTING_GAP.default))


def unmatched_report_days(db: Session, tenant_id: object) -> int:
    said = resolve_value(db, _DOMAIN, UNMATCHED_DAYS.key, tenant_id=tenant_id)  # type: ignore[arg-type]
    return int(str(said or UNMATCHED_DAYS.default))


def login_name(db: Session, tenant_id: object, service: str, customer: str) -> str:
    pattern = str(
        resolve_value(db, _DOMAIN, LOGIN_NAME.key, tenant_id=tenant_id)  # type: ignore[arg-type]
        or LOGIN_NAME.default
    )
    said = pattern.replace("{service}", service).replace("{customer}", customer)
    kept = "".join(c for c in said if c.isalnum() or c in "._@-")
    return (kept or service)[:150]
