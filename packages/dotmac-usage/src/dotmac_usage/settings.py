"""Choices of usage counting."""

from __future__ import annotations

from typing import Any, Final

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

USAGE_DOMAIN: Final = SettingDomain("usage")


def _number(key: str, default: int, low: int, high: int, label: str, said: str) -> Any:
    return SettingSpec(
        domain=USAGE_DOMAIN,
        key=key,
        value_type=SettingValueType("integer"),
        default=default,
        label=label,
        description=said,
        min_value=low,
        max_value=high,
    )


STALE_HOURS = _number(
    "counter.stale_hours",
    24,
    1,
    720,
    "A quiet counter is not known after, hours",
    "Nothing is stopped or charged because of it.",
)
LOOKBACK_DAYS = _number(
    "feed.lookback_days",
    7,
    1,
    62,
    "Read session reports of this many days",
    "How far back the first read goes, and how long a session that said no stop "
    "is looked at.",
)
_SPECS = (STALE_HOURS, LOOKBACK_DAYS)
register_specs(list(_SPECS))
SETTING_KEYS = tuple(spec.key for spec in _SPECS)

__all__ = [
    "LOOKBACK_DAYS",
    "SETTING_KEYS",
    "STALE_HOURS",
    "USAGE_DOMAIN",
]
