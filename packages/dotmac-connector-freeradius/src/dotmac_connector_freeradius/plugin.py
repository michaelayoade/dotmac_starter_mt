"""Manifest and plugin for the FreeRADIUS connector (SPI >=1.7,<2.0).

Claimed digests below are of the contracts this platform publishes
(``dotmac_network_control.capabilities``). A schema change is a new capability
id and a new claim here, never a silent edit to either side.

The connector runs inside the application: the password of a login is asked for
through ``dotmac_integration.owner_secrets``, once per request.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

import sqlalchemy as sa
from dotmac_integration.spi import (
    CapabilityDeclaration,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    EgressDeclaration,
    FleetPortRange,
    FleetTargetDeclaration,
    PollHandler,
    ProvisioningHandler,
    RequestHandler,
    SecretBindingDeclaration,
    SpiRange,
    canonical_digest,
)

from dotmac_connector_freeradius.clients import FreeRadiusClients
from dotmac_connector_freeradius.coa import UdpCoaPort
from dotmac_connector_freeradius.config import CONFIG_SCHEMA, target_config
from dotmac_connector_freeradius.database import SqlAlchemyRadiusDb
from dotmac_connector_freeradius.polling import FreeRadiusPollHandler
from dotmac_connector_freeradius.ports import (
    CoaPort,
    RadiusDbPort,
    SecretFetchPort,
)
from dotmac_connector_freeradius.provisioning import (
    DISCONNECT_CAPABILITY,
    PROJECTION_CAPABILITY,
    DbFactory,
    FreeRadiusProvisioningHandler,
)
from dotmac_connector_freeradius.render import Refused

CONNECTOR_KEY: Final = "freeradius"
OBSERVATION_CAPABILITY: Final = "network.access_observation.v2"

CLIENTS_CAPABILITY: Final = "network.sign_in_clients.read.v1"

FREERADIUS_DSN: Final = "freeradius_dsn"
ROW_KEY: Final = "row_key"
#: The other sign-in servers the other writer keeps, one address a line.
OTHER_DSNS: Final = "other_dsns"


def _refuse_open_line(dsn: str) -> None:
    """A server on another machine only over a connection whose certificate is
    checked: passwords cross it."""
    url = sa.engine.make_url(dsn)
    if url.get_backend_name() == "sqlite":
        return
    # the address part is not the whole of it: the query can name the host
    elsewhere = {"host", "hostaddr", "service", "servicefile"} & set(url.query)
    if not elsewhere and url.host in (None, "", "localhost", "127.0.0.1", "::1"):
        return
    checked = ("verify-ca", "verify-full")
    if (
        not elsewhere
        and url.get_backend_name() == "postgresql"
        and url.query.get("sslmode") in checked
    ):
        return
    raise Refused("tls_required")


PROJECTION_CONTRACT_DIGEST: Final = (
    "fdb8f8f4f478a31a26e3e99e8b7e3ca4eb0a95b66a8905ddc9597ed4eb7af4b0"
)
OBSERVATION_CONTRACT_DIGEST: Final = (
    "d0c94891de19953033ccab55991fbc0a0f00184f43bdfb09d35ecc76d9d5eeb2"
)
CLIENTS_CONTRACT_DIGEST: Final = (
    "cde498b668980ac9f9a5d0ad204ec069f5d5d9bf22107cba5c203994b3f32318"
)
DISCONNECT_CONTRACT_DIGEST: Final = (
    "2168e1a4ea2d24cd9e5979b458e6df8de222ade29f228406dbce769c5f7a0c95"
)

MANIFEST = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a2",
    spi_range=SpiRange.parse(">=1.7,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=PROJECTION_CAPABILITY,
            config_schema=CONFIG_SCHEMA,
            modes=frozenset({ConnectorMode.PROVISION}),
            claims_contract_digest=PROJECTION_CONTRACT_DIGEST,
        ),
        CapabilityDeclaration(
            capability_id=OBSERVATION_CAPABILITY,
            config_schema=CONFIG_SCHEMA,
            modes=frozenset({ConnectorMode.POLL}),
            claims_contract_digest=OBSERVATION_CONTRACT_DIGEST,
        ),
        CapabilityDeclaration(
            capability_id=CLIENTS_CAPABILITY,
            config_schema=CONFIG_SCHEMA,
            modes=frozenset({ConnectorMode.REQUEST}),
            claims_contract_digest=CLIENTS_CONTRACT_DIGEST,
        ),
        CapabilityDeclaration(
            capability_id=DISCONNECT_CAPABILITY,
            config_schema=CONFIG_SCHEMA,
            modes=frozenset({ConnectorMode.PROVISION}),
            claims_contract_digest=DISCONNECT_CONTRACT_DIGEST,
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=FREERADIUS_DSN,
            description=(
                "SQLAlchemy DSN for the FreeRADIUS SQL target. The role needs "
                "SELECT/INSERT/DELETE on radcheck, radreply and radusergroup, "
                "SELECT on radacct, radpostauth and nas, and SELECT/INSERT/"
                "DELETE on the owner table."
            ),
        ),
        SecretBindingDeclaration(
            name=ROW_KEY,
            description=(
                "A long random value that keys the marks of the logins written "
                "here. It is never stored on the sign-in server."
            ),
        ),
        SecretBindingDeclaration(
            name=OTHER_DSNS,
            required=False,
            description=(
                "The other sign-in servers that hold logins too, one address a "
                "line, read only: a login that stands on one is not taken over."
            ),
        ),
    ),
    # The database is the connection's own setting (the DSN secret): no host is
    # named here.
    egress=EgressDeclaration(hosts=()),
    fleet_targets=FleetTargetDeclaration(
        port_ranges=(
            FleetPortRange("udp", 3799, 3799),
            FleetPortRange("udp", 1700, 1700),
        )
    ),
)


class _EngineCache:
    """One engine per (DSN, tables) — connectors are process-global."""

    def __init__(self) -> None:
        self._ports: dict[str, SqlAlchemyRadiusDb] = {}

    def db_for(
        self, config: Mapping[str, object], secrets: Mapping[str, object]
    ) -> RadiusDbPort:
        settings = target_config(config)
        dsn_value = secrets.get(FREERADIUS_DSN)
        dsn = dsn_value if isinstance(dsn_value, str) else None
        if not dsn:
            raise RuntimeError("freeradius_dsn secret binding is not materialized")
        key = canonical_digest(
            {
                "dsn": dsn,
                "tables": [
                    settings.radcheck_table,
                    settings.radreply_table,
                    settings.radusergroup_table,
                    settings.radacct_table,
                    settings.radpostauth_table,
                    settings.nas_table,
                    settings.owner_table,
                ],
            }
        )
        _refuse_open_line(dsn)
        others = str(secrets.get(OTHER_DSNS) or "").split()
        for other in others:
            _refuse_open_line(other)
        key = canonical_digest({"own": key, "others": others})
        port = self._ports.get(key)
        if port is None:
            port = SqlAlchemyRadiusDb(
                # no statement's values in an error: one of them is a password
                sa.create_engine(dsn, pool_pre_ping=True, hide_parameters=True),
                radcheck_table=settings.radcheck_table,
                radreply_table=settings.radreply_table,
                radusergroup_table=settings.radusergroup_table,
                radacct_table=settings.radacct_table,
                radpostauth_table=settings.radpostauth_table,
                nas_table=settings.nas_table,
                owner_table=settings.owner_table,
                others=tuple(
                    sa.create_engine(other, pool_pre_ping=True, hide_parameters=True)
                    for other in others
                ),
            )
            self._ports[key] = port
        return port


class FreeRadiusConnector:
    """Process-global plugin; ports are assembly-bindable seams."""

    device_sessions = {"change": 4}
    #: The allowed range is for the disconnect requests; the database is named
    #: in the sealed line, which the range does not bound.
    range_words = (
        "The routers that may be asked to end a session (address range)",
        "The database is named in the sealed line",
    )
    #: A new database line asks the other passwords again.
    secrets_that_say_where = (FREERADIUS_DSN,)

    def range_ports(self, config: Mapping[str, object]) -> tuple[int, ...]:
        """The connector's own disconnect ports, all of its ceiling."""
        return tuple(span.first_port for span in MANIFEST.fleet_port_ranges)

    def __init__(
        self,
        *,
        secret_fetch: SecretFetchPort | None = None,
        coa_port: CoaPort | None = None,
        db_factory: DbFactory | None = None,
    ) -> None:
        self._cache = _EngineCache()
        self._db_factory: DbFactory = db_factory or self._cache.db_for
        # None means per-request resolution from capability config (the
        # production path); an instance is a test/assembly double.
        self._secret_fetch = secret_fetch
        self._coa = coa_port or UdpCoaPort()

    @property
    def manifest(self) -> ConnectorManifest:
        return MANIFEST

    @property
    def historical_manifests(self) -> tuple[ConnectorManifest, ...]:
        return ()

    @property
    def modes(self) -> frozenset[ConnectorMode]:
        return frozenset(
            {ConnectorMode.PROVISION, ConnectorMode.POLL, ConnectorMode.REQUEST}
        )

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        return FreeRadiusClients(db_factory=self._db_factory)

    def provisioning_handler_for(self, capability_id: str) -> ProvisioningHandler:
        self.manifest.require_declares(capability_id)
        return FreeRadiusProvisioningHandler(
            db_factory=self._db_factory,
            secret_fetch=self._secret_fetch,
            coa_port=self._coa,
        )

    def poll_handler_for(self, capability_id: str) -> PollHandler:
        self.manifest.require_declares(capability_id)
        return FreeRadiusPollHandler(db_factory=self._db_factory)

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        string_secrets = {
            name: value for name, value in secrets.items() if isinstance(value, str)
        }
        try:
            self._db_factory(config, string_secrets).ping()
        except Exception:
            return (Diagnostic(ok=False, code="target_unreachable"),)
        return (Diagnostic(ok=True, code="target_reachable"),)


PLUGIN = FreeRadiusConnector()

__all__ = [
    "CONNECTOR_KEY",
    "DISCONNECT_CONTRACT_DIGEST",
    "FREERADIUS_DSN",
    "MANIFEST",
    "OBSERVATION_CAPABILITY",
    "OBSERVATION_CONTRACT_DIGEST",
    "PLUGIN",
    "PROJECTION_CONTRACT_DIGEST",
    "FreeRadiusConnector",
]
