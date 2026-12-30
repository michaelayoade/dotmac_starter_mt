"""What the control plane itself needs, entered on its Setup page. Platform
settings; no secret here is ever shown, and the web app can open none."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

DOMAIN: Final = SettingDomain("deployment_control")
#: Changed on the Setup page only; the general settings roads refuse them.
_OWNED: Final = {"owned_by": "deployment.setup", "change_in": "Deployments, Setup"}


def _text(key: str, label: str, default: str = "", **more: object) -> SettingSpec[str]:
    return SettingSpec(
        domain=DOMAIN,
        key=key,
        value_type=SettingValueType.string,
        default=default,
        label=label,
        description=label,
        **_OWNED,
        **more,  # type: ignore[arg-type]
    )


def _number(key: str, label: str, default: int, most: int) -> SettingSpec[int]:
    return SettingSpec(
        domain=DOMAIN,
        key=key,
        value_type=SettingValueType.integer,
        default=default,
        min_value=1,
        max_value=most,
        label=label,
        description=label,
        **_OWNED,
    )


ENVIRONMENTS: Final = _text("environments", "Environments offered", "test,live")
AGENT_ADDRESS: Final = _text("agent_address", "Address servers connect to")
#: Only the hash: the web app compares it and nobody opens it.
AGENT_DOOR_HASH: Final = _text("agent_door_hash", "Front door secret (hash)")
#: Sealed to the signer's private key; the web app cannot open it.
ORDER_KEY: Final = _text("order_key_sealed", "Order key, sealed")
ORDER_PUBLIC_KEY: Final = _text("order_public_key", "Order key, public half")
SIGNER_SEEN: Final = _text("signer_seen_at", "Signer last seen")
SIGNER_SILENT_MINUTES: Final = _number(
    "signer_silent_minutes", "The signer is silent after (minutes)", 10, 24 * 60
)
SILENT_MINUTES: Final = _number(
    "server_silent_minutes", "A server is silent after (minutes)", 15, 24 * 60
)
DISK_WARN_GB: Final = _number("server_disk_warn_gb", "Warn below (GB free)", 5, 1000)
BACKUP_HOURS: Final = _number(
    "backup_report_hours", "Alarm when no backup result for (hours)", 26, 24 * 31
)

register_specs(
    [
        ENVIRONMENTS,
        AGENT_ADDRESS,
        AGENT_DOOR_HASH,
        ORDER_KEY,
        ORDER_PUBLIC_KEY,
        SIGNER_SEEN,
        SIGNER_SILENT_MINUTES,
        SILENT_MINUTES,
        DISK_WARN_GB,
        BACKUP_HOURS,
    ]
)
