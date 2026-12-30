"""How long an outage proposed from an alarm waits for a person."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs

DOMAIN: Final = SettingDomain("network_outages")

PROPOSAL_LAPSE_HOURS: Final = SettingSpec(
    domain=DOMAIN,
    key="proposal_lapse_hours",
    value_type=SettingValueType("integer"),
    default=24,
    label="Hours a proposed outage waits for a person",
    description="Not confirmed by then, it is dropped. The alarm stays.",
    min_value=1,
    max_value=720,
)

EARLIER_TICKET_HOURS: Final = SettingSpec(
    domain=DOMAIN,
    key="earlier_ticket_hours",
    value_type=SettingValueType("integer"),
    default=24,
    label="Hours before an outage began that a ticket is offered to be linked",
    description="Only open tickets of customers the outage hits are offered.",
    min_value=1,
    max_value=720,
)

register_specs([PROPOSAL_LAPSE_HOURS, EARLIER_TICKET_HOURS])
