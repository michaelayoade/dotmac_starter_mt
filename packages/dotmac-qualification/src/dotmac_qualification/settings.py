"""The distances of the three "can it be reached" checks, per company."""

from typing import Final

from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
)


def _metres(key: str, default: int, label: str) -> SettingSpec[int]:
    return SettingSpec(
        domain=SettingDomain("qualification"),
        key=key,
        value_type=SettingValueType("integer"),
        default=default,
        label=label,
        description=label,
    )


FIBRE_REACH_M: Final = _metres(
    "fibre_reach_m", 2000, "Fibre point: can be reached up to (metres)"
)
CABINET_REACH_M: Final = _metres(
    "cabinet_reach_m", 1500, "Cabinet: can be reached up to (metres)"
)
MAST_REACH_M: Final = _metres(
    "mast_reach_m", 0, "Mast or access point: near enough up to (metres, 0: not asked)"
)
MAST_KINDS: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("qualification"),
    key="mast_site_kinds",
    value_type=SettingValueType("string"),
    default="mast, access point",
    label="Kinds of site that count as a mast or access point",
    description="Separated by commas.",
)
SPECS: Final = (FIBRE_REACH_M, CABINET_REACH_M, MAST_REACH_M, MAST_KINDS)
register_specs(list(SPECS))

__all__ = [
    "CABINET_REACH_M",
    "FIBRE_REACH_M",
    "MAST_KINDS",
    "MAST_REACH_M",
    "SPECS",
]
