"""Settings of fibre coverage."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

FIBER_DOMAIN: Final = SettingDomain("fiber_plant")

CABINET_REACH_M: Final = SettingSpec(
    domain=FIBER_DOMAIN,
    key="cabinet_reach_m",
    value_type=SettingValueType("integer"),
    default=1500,
    label="How far a cabinet reaches (metres)",
    description="Used for coverage answers where nothing else measures distances.",
    min_value=1,
    max_value=100_000,
)

STRAND_COLOURS: Final = SettingSpec(
    domain=FIBER_DOMAIN,
    key="strand_colours",
    value_type=SettingValueType("string"),
    default="blue,orange,green,brown,slate,white,red,black,yellow,violet,rose,aqua",
    label="Strand colours, in order",
    description="Given to a cable's strands as they are added; they repeat.",
)

CHANGE_APPROVAL: Final = SettingSpec(
    domain=FIBER_DOMAIN,
    key="plant_change_needs_approval",
    value_type=SettingValueType("boolean"),
    default=False,
    label="A plant change waits for approval",
    description="Points, cables and splitter ports then change only that way. "
    "Needs the Approvals module; without it a change is refused.",
)

INSTALL_WEAKEST_DBM: Final = SettingSpec(
    domain=FIBER_DOMAIN,
    key="install_weakest_dbm",
    value_type=SettingValueType("integer"),
    default=-27,
    label="Weakest power that passes an installation test (dBm)",
    description="",
    min_value=-40,
    max_value=0,
)

SPECS: Final = (CABINET_REACH_M, STRAND_COLOURS, CHANGE_APPROVAL, INSTALL_WEAKEST_DBM)
register_specs(list(SPECS))
