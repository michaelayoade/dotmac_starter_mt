"""Party's choices per company."""

from typing import Any, Final

from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
)

IDENTITY_CONSENT_REQUIRED: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("party"),
    key="identity.consent_required",
    value_type=SettingValueType("boolean"),
    default=True,
    label="Consent before an identity check",
    description="Record the person's consent before an identity check is asked.",
)


def _number(key: str, default: int, least: int, most: int, words: str) -> Any:
    return SettingSpec(
        domain=SettingDomain("party"),
        key=key,
        value_type=SettingValueType("integer"),
        default=default,
        min_value=least,
        max_value=most,
        label=words,
        description=words,
    )


#: One count for every road that asks an address to confirm a yes.
ADDRESS_ASK_DAYS: Final = _number(
    "address.ask_days",
    30,
    1,
    3650,
    "Days before an address is asked again to confirm a yes",
)
CODE_MINUTES: Final = _number(
    "address.code_minutes", 10, 2, 60, "A code to a new address lasts (minutes)"
)
CODE_TRIES: Final = _number("address.code_tries", 5, 1, 10, "Wrong tries for one code")
CODES_PER_PERSON: Final = _number(
    "address.codes_per_person", 3, 1, 20, "Codes one person may ask for in an hour"
)
CODES_PER_ADDRESS: Final = _number(
    "address.codes_per_address", 3, 1, 20, "Codes one address is sent in an hour"
)
CODE_PHONE_CHANNEL: Final = SettingSpec(
    domain=SettingDomain("party"),
    key="address.code_phone_channel",
    value_type=SettingValueType("string"),
    default="sms",
    label="Channel for a code to a phone number",
    description="The code of a connected channel that writes to phone numbers.",
)
ADDRESS_CODES: Final = (
    CODE_MINUTES,
    CODE_TRIES,
    CODES_PER_PERSON,
    CODES_PER_ADDRESS,
)
register_specs(
    [IDENTITY_CONSENT_REQUIRED, CODE_PHONE_CHANNEL, ADDRESS_ASK_DAYS, *ADDRESS_CODES]
)

__all__ = [
    "ADDRESS_ASK_DAYS",
    "ADDRESS_CODES",
    "CODE_PHONE_CHANNEL",
    "IDENTITY_CONSENT_REQUIRED",
]
