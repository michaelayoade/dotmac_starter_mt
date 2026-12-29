"""The learning module's settings."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.settings_resolver import (
    SettingDomain,
    SettingSpec,
    SettingValueType,
    register_specs,
)

CONFIRM_OWN: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("learning"),
    key="confirm_own_attendance",
    value_type=SettingValueType.boolean,
    default=False,
    label="People may confirm their own attendance",
    description="A super administrator always may.",
)

register_specs([CONFIRM_OWN])

__all__ = ["CONFIRM_OWN"]
