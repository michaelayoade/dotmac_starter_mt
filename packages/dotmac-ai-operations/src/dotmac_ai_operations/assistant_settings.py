"""The assistant's settings. It works with all of them as they start: off."""

from __future__ import annotations

from typing import Any, Final

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

DOMAIN: Final = SettingDomain("ai")


def _spec(
    key: str, kind: SettingValueType, default: object, label: str, **more: Any
) -> SettingSpec[Any]:
    return SettingSpec(
        domain=DOMAIN,
        key=key,
        value_type=kind,
        default=default,
        label=label,
        description=label,
        **more,
    )


ENABLED: Final = _spec("enabled", SettingValueType.boolean, False, "Assistant on")
CONNECTION: Final = _spec(
    "connection", SettingValueType.string, "", "Connection that answers"
)
#: Nothing is released until somebody says so.
RELEASED: Final = _spec(
    "released_data", SettingValueType.string, "", "Data the assistant may read"
)
#: Customers and staff write anything into free text: released on its own.
RELEASED_FREE_TEXT: Final = _spec(
    "released_free_text",
    SettingValueType.string,
    "",
    "Data whose free text the assistant may read",
)
PERSON_MONTHLY: Final = _spec(
    "person_monthly_questions",
    SettingValueType.integer,
    100,
    "Questions a person may ask in a month",
    min_value=1,
    max_value=100_000,
)
MONTHLY: Final = _spec(
    "monthly_questions",
    SettingValueType.integer,
    2000,
    "Questions for everybody in a month",
    min_value=1,
    max_value=1_000_000,
)

register_specs(
    [ENABLED, CONNECTION, RELEASED, RELEASED_FREE_TEXT, PERSON_MONTHLY, MONTHLY]
)

__all__ = [
    "CONNECTION",
    "DOMAIN",
    "ENABLED",
    "MONTHLY",
    "PERSON_MONTHLY",
    "RELEASED",
    "RELEASED_FREE_TEXT",
]
