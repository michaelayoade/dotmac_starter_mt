"""What an organisation may choose about its exchange rates. Declared with the
module: the manifest imports this file, which registers the specs."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

DOMAIN: Final = SettingDomain("fx_policy")
#: The point a connected source of rates gives to: a `Partner` whose target is
#: ``(db, tenant_id, base) -> (day, {currency: units of it for one of base})``,
#: or None where no source is connected.
RATE_FEED: Final = "fx_policy.rate_feed"

MAX_RATE_AGE_DAYS: Final[SettingSpec[int]] = SettingSpec(
    domain=DOMAIN,
    key="max_rate_age_days",
    value_type=SettingValueType.integer,
    default=7,
    min_value=0,
    max_value=3650,
    label="Greatest age of an exchange rate, in days",
    description="An older rate is refused, with the date it has.",
)
FETCH_CURRENCIES: Final[SettingSpec[str]] = SettingSpec(
    domain=DOMAIN,
    key="fetch_currencies",
    value_type=SettingValueType.string,
    default="",
    label="Currencies to fetch rates for",
    description="Codes with commas. Needs a connected rate source.",
)
BOOKS_SOURCE: Final[SettingSpec[str]] = SettingSpec(
    domain=DOMAIN,
    key="books_source",
    value_type=SettingValueType.string,
    default="by_hand",
    allowed={"any", "by_hand", "fetched"},
    label="Which rates the books take",
    description="Any, only those entered by hand or import, or only fetched ones.",
)
SPECS: Final = (MAX_RATE_AGE_DAYS, FETCH_CURRENCIES, BOOKS_SOURCE)

register_specs(list(SPECS))
