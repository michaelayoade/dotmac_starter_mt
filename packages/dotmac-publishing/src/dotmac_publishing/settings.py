"""How long publishing waits before a person is asked."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
)

__all__ = ["HOURS_TO_WAIT", "SPECS"]

HOURS_TO_WAIT: Final = SettingSpec(
    domain=SettingDomain("publishing"),
    key="hours_to_wait",
    value_type=SettingValueType("integer"),
    default=24,
    min_value=1,
    max_value=720,
    label="Hours a post may be on its way",
    description="After this a person is asked, and it never goes out by itself.",
)
SPECS: Final = (HOURS_TO_WAIT,)
register_specs(list(SPECS))
