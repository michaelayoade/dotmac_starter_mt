"""How long remote access is given for, unless less is chosen."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

DOMAIN: Final = SettingDomain("remote_access")
#: Never above the service's own ceiling of eight hours.
LONGEST_MINUTES: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="longest_minutes",
    value_type=SettingValueType.integer,
    default=60,
    min_value=5,
    max_value=480,
    label="Longest remote access (minutes)",
    description="Longest remote access (minutes)",
)
TELL_AFTER_MINUTES: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="tell_unconfirmed_minutes",
    value_type=SettingValueType.integer,
    default=30,
    min_value=1,
    max_value=10080,
    label="Tell a person when closing is unconfirmed after (minutes)",
    description="Tell a person when closing is unconfirmed after (minutes)",
)
register_specs([LONGEST_MINUTES, TELL_AFTER_MINUTES])
