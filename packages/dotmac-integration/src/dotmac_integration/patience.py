"""How long a failing record or send of an organisation is tried again."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final

from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
)

from dotmac_integration.policy import ExecutionPolicy

GIVE_UP_HOURS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="flow.give_up_hours",
    value_type=SettingValueType("integer"),
    default=72,
    label="Hours a failing record or message is tried again",
    description="After this it is given up and a person decides.",
    min_value=1,
    max_value=720,
)
register_specs([GIVE_UP_HOURS])


def first_failure(row: Any, moment: datetime) -> datetime:
    """When this record or send first failed; ``moment`` if it is the first."""
    first: datetime | None = getattr(row, "first_failed_at", None)
    if first is None:
        return moment
    return first if first.tzinfo else first.replace(tzinfo=UTC)


def too_long(first: datetime, moment: datetime, policy: ExecutionPolicy) -> bool:
    window = policy.give_up_after_seconds
    return window is not None and moment - first >= timedelta(seconds=window)
