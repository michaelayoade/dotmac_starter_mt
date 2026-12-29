"""Finding a job of another application while a person waits.

A connector of its own with a key of its own: the web process has to be able to
read this key, and it gives a search and nothing more. The key of the lists is
never readable there. The words travel in the body of a POST. No exception
carries an address, a key, a word or a byte of an answer.
"""

from __future__ import annotations

import ipaddress
import json
import socket
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from dotmac_integration.app_feed import KEY_HEADER
from dotmac_integration.checked_connection import (
    CheckedConnectionError,
    CheckedResponse,
    checked_ask,
)
from dotmac_integration.spi import (
    DEVELOPER_CONFIG_KEY,
    CapabilityDeclaration,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    EgressDeclaration,
    FleetPortRange,
    FleetTargetDeclaration,
    QueryRequest,
    QueryResult,
    QueryStatus,
    RequestHandler,
    SecretBindingDeclaration,
    SpiRange,
    bound_network_targets,
)

CONNECTOR_KEY: Final = "other_app_search"
CAPABILITY: Final = "app.work.find.v1"
KEY_BINDING: Final = "other_app_search_key"
PATH: Final = "/api/integrations/work-search"
#: A person is waiting.
TIMEOUT: Final = 5.0
MAX_BYTES: Final = 64 * 1024

_TEXT: Final = {"type": "string", "minLength": 1}
CONFIG_SCHEMA: Final[dict[str, object]] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["address", "port"],
    "properties": {
        "address": {**_TEXT, "minLength": 2, "maxLength": 253},
        "port": {"type": "integer", "minimum": 1, "maximum": 65535},
        "server_name": {**_TEXT, "maxLength": 253},
        "ca_certificate": _TEXT,
        "people_address": {
            **_TEXT,
            "maxLength": 300,
            "title": "Address where people open it",
        },
    },
}

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.8,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=CAPABILITY,
            config_schema=CONFIG_SCHEMA,
            modes=frozenset({ConnectorMode.REQUEST}),
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=KEY_BINDING,
            required=True,
            description="Search key the other application issued: find rights only.",
        ),
    ),
    egress=EgressDeclaration(hosts=()),
    fleet_targets=FleetTargetDeclaration(
        port_ranges=(
            FleetPortRange("tcp", 80, 80),
            FleetPortRange("tcp", 443, 443),
            FleetPortRange("tcp", 1024, 65535),
        )
    ),
)


def _on_this_computer(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class SearchClient:
    config: Mapping[str, object] = field(repr=False)
    key: str = field(repr=False)
    resolve: Callable[..., Any] = socket.getaddrinfo
    connect: Callable[..., socket.socket] = socket.create_connection

    def ask(self, words: str) -> CheckedResponse:
        """``CheckedConnectionError`` where nothing answered."""
        address = str(self.config["address"])
        # plain HTTP is for a developer asking this computer, and nothing else
        plain = self.config.get(DEVELOPER_CONFIG_KEY) is True and _on_this_computer(
            address
        )
        server_name = self.config.get("server_name")
        certificate = self.config.get("ca_certificate")
        return checked_ask(
            bound_network_targets(self.config),
            address,
            int(str(self.config["port"])),
            path=PATH,
            headers={
                KEY_HEADER: self.key,
                "Content-Type": "application/json",
                "Accept-Encoding": "identity",
            },
            body=json.dumps({"words": words}).encode(),
            tls=not plain,
            this_computer=plain,
            timeout=TIMEOUT,
            max_bytes=MAX_BYTES,
            server_name=None if server_name is None else str(server_name),
            ca_certificate=None if certificate is None else str(certificate),
            resolve=self.resolve,
            connect=self.connect,
        )


@dataclass(frozen=True, slots=True)
class _Test:
    """A real search for a word, whose answer is thrown away."""

    plugin: Any

    def query(self, request: QueryRequest) -> QueryResult:
        client = self.plugin.live_client(
            CAPABILITY, config=request.config, secrets=request.secrets
        )
        try:
            response = client.ask("test")
        except (CheckedConnectionError, KeyError, ValueError):
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        if response.status != 200:
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        return QueryResult(QueryStatus.SUCCEEDED, {})


@dataclass(frozen=True, slots=True)
class WorkSearchConnector:
    """The arguments are seams for tests."""

    resolve: Callable[..., Any] = socket.getaddrinfo
    connect: Callable[..., socket.socket] = socket.create_connection
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.REQUEST})
    live_capabilities: tuple[str, ...] = (CAPABILITY,)
    live_secrets: tuple[str, ...] = (KEY_BINDING,)
    test_question: tuple[str, Mapping[str, object]] = (CAPABILITY, {})

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        return _Test(self)

    def live_client(
        self,
        capability_id: str,
        *,
        config: Mapping[str, object],
        secrets: Mapping[str, object],
    ) -> SearchClient:
        self.manifest.require_declares(capability_id)
        return SearchClient(
            config, str(secrets[KEY_BINDING]), self.resolve, self.connect
        )

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        """Shape and key presence only: no I/O."""
        if not config.get("address") or not config.get("port"):
            return (Diagnostic(ok=False, code="config_invalid"),)
        if not secrets.get(KEY_BINDING):
            return (Diagnostic(ok=False, code="key_missing"),)
        return (Diagnostic(ok=True, code="config_valid"),)


PLUGIN: Final = WorkSearchConnector()
