"""Referrals' choices per company."""

from typing import Final

from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
)

_DOMAIN: Final = SettingDomain("referrals")


def _spec(key: str, kind: str, default, label: str) -> SettingSpec:
    return SettingSpec(
        domain=_DOMAIN,
        key=key,
        value_type=SettingValueType(kind),
        default=default,
        label=label,
        description=label,
    )


PROGRAMME_ON: Final = _spec("programme_on", "boolean", True, "Referral programme on")
REWARD_AUTO: Final = _spec(
    "reward_auto", "boolean", False, "Approve a reward without a person"
)
REWARD_AMOUNT: Final = _spec("reward_amount", "integer", 0, "Reward")
REWARD_CURRENCY: Final = _spec("reward_currency", "string", "NGN", "Reward currency")
WINDOW_DAYS: Final = _spec("window_days", "integer", 90, "Days to qualify")
REWARD_LIMIT: Final = _spec(
    "reward_limit",
    "integer",
    0,
    "Most one referrer is given in 12 months (0: no limit)",
)
SPECS: Final = (
    PROGRAMME_ON,
    REWARD_AUTO,
    REWARD_AMOUNT,
    REWARD_CURRENCY,
    WINDOW_DAYS,
    REWARD_LIMIT,
)
register_specs(list(SPECS))

__all__ = [
    "PROGRAMME_ON",
    "REWARD_AMOUNT",
    "REWARD_AUTO",
    "REWARD_CURRENCY",
    "REWARD_LIMIT",
    "SPECS",
    "WINDOW_DAYS",
]
