"""How often devices are read and how long readings are kept."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.keeping_times import keeping_setting
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

DOMAIN: Final = SettingDomain("network_monitoring")


def _number(
    key: str, default: int, label: str, said: str, low: int, high: int
) -> SettingSpec:
    return SettingSpec(
        domain=DOMAIN,
        key=key,
        value_type=SettingValueType("integer"),
        default=default,
        label=label,
        description=said,
        min_value=low,
        max_value=high,
    )


READ_EVERY: Final = _number(
    "read_every_seconds",
    300,
    "Seconds between readings of a device",
    "A watched device is read again after this long.",
    60,
    86400,
)
PER_RUN: Final = _number(
    "devices_per_run",
    5,
    "Devices read in one run",
    "The job runs each minute and reads at most this many, one after another.",
    1,
    100,
)
KEEP_DAYS: Final = _number(
    "keep_readings_days",
    14,
    "Days single readings are kept",
    "Older readings are also kept as one line an hour.",
    1,
    365,
)
KEEP_HOURS_DAYS: Final = _number(
    "keep_hours_days",
    365,
    "Days hourly readings are kept",
    "Older hourly lines are removed.",
    7,
    3650,
)
#: The least: a year of terms or of returns, and a month to file or complain.
KEEP_UP_DOWN_DAYS: Final = _number(
    "keep_up_down_days",
    730,
    "Days down times are kept",
    "Evidence for compensation and returns. A device's newest one stays.",
    400,
    3650,
)
#: Kept always until the administrator sets a time: what the law asks is theirs.
KEEP_MONTHS: Final = keeping_setting(
    DOMAIN,
    "keep_readings_months",
    "Months single readings are kept at all",
    "0: always. Older readings whose hour is summed are removed; the newest of "
    "each device, figure and source stays.",
)
STATE_GAP_MINUTES: Final = _number(
    "reported_state_gap_minutes",
    60,
    "Minutes without a report before up and down history has a gap",
    "For devices somebody else reads, such as customer devices behind an OLT.",
    5,
    2880,
)
TELL_AFTER: Final = _number(
    "tell_after_seconds",
    360,
    "Seconds an alarm stands before people are told",
    "Long enough for the device above it to be read, so it can hang under that.",
    0,
    86400,
)
SERIOUS: Final = SettingSpec(
    domain=DOMAIN,
    key="serious_severities",
    value_type=SettingValueType("string"),
    default="critical",
    label="Severities told as serious",
    description="Separated by commas. These go by the serious notice.",
)
TROUBLES_ROLE: Final = SettingSpec(
    domain=DOMAIN,
    key="troubles_told_role",
    value_type=SettingValueType("string"),
    default="admin",
    label="Role told of a trouble another module reports",
    description=(
        "A dark port, a weak signal, unsaved changes. Empty, or a role nobody "
        "holds: the super administrators."
    ),
)
PROPOSE_OUTAGES: Final = SettingSpec(
    domain=DOMAIN,
    key="propose_outages",
    value_type=SettingValueType("boolean"),
    default=True,
    label="A serious alarm proposes an outage",
    description="A person confirms it before any customer is told.",
)

SPECS: Final = (
    PROPOSE_OUTAGES,
    TROUBLES_ROLE,
    READ_EVERY,
    PER_RUN,
    KEEP_DAYS,
    KEEP_HOURS_DAYS,
    KEEP_MONTHS,
    KEEP_UP_DOWN_DAYS,
    STATE_GAP_MINUTES,
    TELL_AFTER,
    SERIOUS,
)
register_specs(list(SPECS))
