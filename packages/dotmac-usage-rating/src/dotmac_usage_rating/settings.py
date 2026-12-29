"""Whether and from when extra use is charged. Both start closed."""

from __future__ import annotations

from typing import Any, Final

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

RATING_DOMAIN: Final = SettingDomain("usage_rating")


def _spec(key: str, kind: str, default: Any, label: str, said: str, **more: Any) -> Any:
    return SettingSpec(
        domain=RATING_DOMAIN,
        key=key,
        value_type=SettingValueType(kind),
        default=default,
        label=label,
        description=said,
        **more,
    )


CHARGE_USAGE = _spec(
    "charge.on",
    "boolean",
    False,
    "Charge extra data",
    "Off: extra use is counted and shown, never charged.",
)
CHARGE_FROM = _spec(
    "charge.from_day",
    "string",
    "",
    "Charge extra data from (yyyy-mm-dd)",
    "Empty: nothing is charged. A month that began before this day is never charged.",
)
GRACE_DAYS = _spec(
    "period.grace_days",
    "integer",
    3,
    "Days after a month before it is worked out",
    "Gives late session reports time to arrive.",
    min_value=0,
    max_value=30,
)
MONTHS_BACK = _spec(
    "period.months_back",
    "integer",
    2,
    "Charge late months by itself up to this many months back",
    "An older month stays listed with its amount until a person charges it.",
    min_value=0,
    max_value=24,
)
PRICE_BACKDATED = _spec(
    "price.backdated",
    "boolean",
    False,
    "Accept a price or plan allowance from a past day",
    "Off: a new one starts today at the earliest, so nothing worked out changes.",
)
WARN_AT = _spec(
    "warn.at_percent",
    "string",
    "80,100",
    "Tell the customer at these shares of the month's data (percent)",
    "Numbers separated by commas. Empty: no message.",
)
_SPECS = (
    WARN_AT,
    PRICE_BACKDATED,
    CHARGE_USAGE,
    CHARGE_FROM,
    GRACE_DAYS,
    MONTHS_BACK,
)
register_specs(list(_SPECS))
SETTING_KEYS = tuple(spec.key for spec in _SPECS)

__all__ = [
    "CHARGE_FROM",
    "CHARGE_USAGE",
    "GRACE_DAYS",
    "PRICE_BACKDATED",
    "SETTING_KEYS",
    "WARN_AT",
]
