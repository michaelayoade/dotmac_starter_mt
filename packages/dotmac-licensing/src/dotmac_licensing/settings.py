"""The licence key: sealed to the signer, its public half for installations."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

DOMAIN: Final[SettingDomain] = SettingDomain("licensing")


def _text(key: str, label: str) -> SettingSpec[str]:
    return SettingSpec(
        domain=DOMAIN,
        key=key,
        value_type=SettingValueType("string"),
        default="",
        label=label,
        owned_by="licensing.signer",
        change_in="Licences",
    )


KEY: Final = _text("licence_key_sealed", "Licence key, sealed")
PUBLIC_KEY: Final = _text("licence_public_key", "Licence key, public half")
register_specs([KEY, PUBLIC_KEY])
