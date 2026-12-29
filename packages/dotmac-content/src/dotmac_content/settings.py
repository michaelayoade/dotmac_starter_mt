"""Content's choices per company."""

from typing import Final

from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
)

__all__ = ["POST_APPROVAL", "SPECS"]

POST_APPROVAL: Final = SettingSpec(
    domain=SettingDomain("content"),
    key="post_needs_approval",
    value_type=SettingValueType("boolean"),
    default=False,
    label="A post waits for approval before it is ready",
    description="Off: whoever writes posts makes them ready. On: needs the "
    "Approvals module; without it a post is refused.",
)
SPECS: Final = (POST_APPROVAL,)
register_specs(list(SPECS))
