"""What an administrator sets for approvals as a whole."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

SETTINGS_DOMAIN: Final = SettingDomain("approvals")

#: A waiting approval or task is reminded of after this many working days, and
#: again after each further such stretch. 0: no reminders.
REMINDER_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="reminder.working_days",
    value_type=SettingValueType("integer"),
    default=3,
    label="Remind of a waiting approval after working days",
    description="0 sends no reminder.",
)

#: How long a decision or a withdrawal that could not be told (the job was
#: down) is still told afterwards.
TELL_WITHIN_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="tell.within_days",
    value_type=SettingValueType("integer"),
    default=7,
    min_value=1,
    max_value=365,
    label="Still tell of a decision after this many days",
    description="Anything older is not sent.",
)

register_specs([REMINDER_DAYS, TELL_WITHIN_DAYS])
