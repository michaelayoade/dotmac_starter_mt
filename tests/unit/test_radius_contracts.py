"""The connector claims exactly the contracts that are published."""

from __future__ import annotations

from dotmac_connector_freeradius import MANIFEST
from dotmac_integration.capability_registry import (
    CapabilityContract,
    CapabilityOwner,
)
from dotmac_network_control.capabilities import NETWORK_CAPABILITIES


def test_every_claim_is_the_digest_of_a_published_contract() -> None:
    for declared in MANIFEST.capabilities:
        summary, command, observation = NETWORK_CAPABILITIES[declared.capability_id]
        published = CapabilityContract(
            capability_id=declared.capability_id,
            owner=CapabilityOwner(application="example", module="network_control"),
            summary=summary,
            command_schema=command,
            observation_schema=observation,
        )
        assert declared.claims_contract_digest == published.contract_digest
