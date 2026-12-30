"""How often the public page of a form may be used."""

from __future__ import annotations

from typing import Any

from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

DOMAIN = SettingDomain("forms")


def _count(key: str, label: str, default: int) -> SettingSpec[Any]:
    return SettingSpec(
        domain=DOMAIN,
        key=key,
        value_type=SettingValueType("integer"),
        default=default,
        min_value=1,
        max_value=10000,
        label=label,
        description=label,
    )


PER_ADDRESS = _count(
    "public_per_address", "Public form: tries from one address each hour", 10
)
PER_FORM = _count("public_per_form", "Public form: tries for one form each hour", 200)
#: The one switch over all public forms. Each form is public only once somebody
#: opens it; this shuts every one of them.
ALLOWED: SettingSpec[bool] = SettingSpec(
    domain=DOMAIN,
    key="public_allowed",
    value_type=SettingValueType("boolean"),
    default=True,
    label="Public forms allowed",
    description="Off: no form answers to people without an account.",
)
#: The company's own web addresses besides the application's, for the page a
#: link came from. Empty: the application's alone.
OWN_HOSTS: SettingSpec[str] = SettingSpec(
    domain=DOMAIN,
    key="own_hosts",
    value_type=SettingValueType("string"),
    default="",
    label="Our own web addresses",
    description="Host names, with commas: www.example.com, shop.example.com",
)
register_specs([ALLOWED, PER_ADDRESS, PER_FORM, OWN_HOSTS])

__all__ = ["ALLOWED", "DOMAIN", "OWN_HOSTS", "PER_ADDRESS", "PER_FORM"]
