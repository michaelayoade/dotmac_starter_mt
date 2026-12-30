"""Manifest, mode discipline, claimed digests and SPI conformance."""

from __future__ import annotations

import pytest
from dotmac_connector_freeradius import (
    CONNECTOR_KEY,
    MANIFEST,
    PLUGIN,
    __version__,
)
from dotmac_connector_freeradius.plugin import (
    CLIENTS_CONTRACT_DIGEST,
    DISCONNECT_CONTRACT_DIGEST,
    OBSERVATION_CONTRACT_DIGEST,
    PROJECTION_CONTRACT_DIGEST,
    _refuse_open_line,
)
from dotmac_connector_freeradius.render import Refused
from dotmac_integration.conformance import assert_plugin_conforms
from dotmac_integration.spi import ConnectorMode, SpiVersion, verify_plugin_modes


def test_manifest_identity_modes_and_spi_floor() -> None:
    assert MANIFEST.connector_key == CONNECTOR_KEY == "freeradius"
    assert MANIFEST.version == __version__ == "0.1.0a2"
    assert MANIFEST.spi_range.minimum == SpiVersion(1, 7)
    modes = {
        declaration.capability_id: declaration.modes
        for declaration in MANIFEST.capabilities
    }
    assert modes == {
        "network.access_projection.v2": frozenset({ConnectorMode.PROVISION}),
        "network.access_observation.v2": frozenset({ConnectorMode.POLL}),
        "network.session_disconnect.v2": frozenset({ConnectorMode.PROVISION}),
        "network.sign_in_clients.read.v1": frozenset({ConnectorMode.REQUEST}),
    }
    verify_plugin_modes(PLUGIN)
    assert_plugin_conforms(PLUGIN)


def test_claimed_digests_are_subs_published_contracts() -> None:
    claims = {
        declaration.capability_id: declaration.claims_contract_digest
        for declaration in MANIFEST.capabilities
    }
    assert claims == {
        "network.access_projection.v2": PROJECTION_CONTRACT_DIGEST,
        "network.access_observation.v2": OBSERVATION_CONTRACT_DIGEST,
        "network.session_disconnect.v2": DISCONNECT_CONTRACT_DIGEST,
        "network.sign_in_clients.read.v1": CLIENTS_CONTRACT_DIGEST,
    }


def test_boundaries_are_declared() -> None:
    assert MANIFEST.declares_runtime_boundaries
    assert MANIFEST.declares_fleet_targets
    assert {binding.name for binding in MANIFEST.secret_bindings or ()} == {
        "freeradius_dsn",
        "row_key",
        "other_dsns",
    }
    # no fixed host; only what is set on the connection, TLS required
    assert MANIFEST.egress is not None and MANIFEST.egress.hosts == ()
    ceiling = {
        (item.protocol, item.first_port, item.last_port)
        for item in (
            MANIFEST.fleet_targets.port_ranges if MANIFEST.fleet_targets else ()
        )
    }
    assert ceiling == {("udp", 3799, 3799), ("udp", 1700, 1700)}


def test_no_server_is_reached_that_the_connection_does_not_set() -> None:
    with pytest.raises(RuntimeError, match="freeradius_dsn"):
        PLUGIN._db_factory({}, {})


@pytest.mark.parametrize(
    "dsn",
    [
        "postgresql://reader@db.example.invalid/radius",
        "postgresql://reader@db.example.invalid/radius?sslmode=require",
        "postgresql://reader@/radius?host=db.example.invalid",
    ],
)
def test_another_machine_is_reached_only_over_a_checked_line(dsn: str) -> None:
    with pytest.raises(Refused, match="tls_required"):
        _refuse_open_line(dsn)
