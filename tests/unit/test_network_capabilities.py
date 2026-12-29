"""Every device connector claims exactly the published contract."""

from __future__ import annotations

import pytest
from dotmac_connector_genieacs.plugin import MANIFEST as ACS
from dotmac_connector_olt_cli.plugin import MANIFEST as OLT
from dotmac_connector_routeros.plugin import MANIFEST as ROUTER
from dotmac_integration.capability_registry import (
    CapabilityRegistry,
    require_contract_agreement,
)

from app.example.capabilities import contracts


@pytest.mark.parametrize("manifest", [ACS, OLT, ROUTER], ids=lambda m: m.connector_key)
def test_a_connector_and_the_contracts_agree(manifest) -> None:
    registry = CapabilityRegistry.from_declarations(contracts())

    require_contract_agreement(
        registry,
        manifest,
        capability_ids=tuple(c.capability_id for c in manifest.capabilities),
    )
