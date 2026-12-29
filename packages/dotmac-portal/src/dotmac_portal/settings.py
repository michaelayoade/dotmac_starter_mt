"""The portal's own settings."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.settings_resolver import (
    SettingDomain,
    SettingSpec,
    SettingValueType,
    register_specs,
)

OWN_SHOWN: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("portal"),
    key="staff_see_own_records",
    value_type=SettingValueType.boolean,
    default=True,
    label="Staff see their own records",
    description=(
        "Off: nobody can raise a grievance or an appeal themselves, "
        "or see their payslips here"
    ),
)

register_specs([OWN_SHOWN])

__all__ = ["OWN_SHOWN"]
