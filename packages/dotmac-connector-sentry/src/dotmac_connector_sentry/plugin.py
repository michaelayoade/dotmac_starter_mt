"""Error reports to one Sentry-compatible project: its address and public key
are entered on the connections page. The test sends one made-up report."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Final
from urllib.parse import urlsplit

import httpx
from dotmac_integration.spi import (
    CapabilityDeclaration,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    EgressDeclaration,
    QueryRequest,
    QueryResult,
    QueryStatus,
    RequestHandler,
    SecretBindingDeclaration,
    SpiRange,
)
from dotmac_integration.typed_connection import (
    AddressRefused,
    http_transport,
    was_refused,
)

CONNECTOR_KEY: Final = "sentry"
ERRORS: Final = "monitoring.errors.v1"
#: The published contract this connector claims to implement (ADR-0024 10).
ERRORS_CONTRACT: Final = (
    "ea8864f40ed608b82cda4028db7dc64ff0cbcf59921e79b92e00318a2a16007f"
)
KEY: Final = "key"

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.6,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=ERRORS,
            config_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["address"],
                "properties": {
                    # https://host/project, without the key.
                    "address": {
                        "type": "string",
                        "pattern": r"^https://[^\s?#@]{1,300}/[0-9]{1,20}$",
                    },
                },
            },
            modes=frozenset({ConnectorMode.REQUEST}),
            claims_contract_digest=ERRORS_CONTRACT,
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(name=KEY, description="Public key of the project."),
    ),
    egress=EgressDeclaration(hosts=(), typed_address=True),
)
#: As connections made before it said so are pinned.
_BEFORE: Final = replace(MANIFEST, egress=EgressDeclaration(hosts=()))


@dataclass(frozen=True, slots=True)
class Target:
    address: str
    key: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class _Test:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)

    def query(self, request: QueryRequest) -> QueryResult:
        parts = urlsplit(str(request.config.get("address") or ""))
        prefix, _, project = parts.path.rpartition("/")
        url = f"https://{parts.netloc}{prefix}/api/{project}/store/"
        header = f"Sentry sentry_version=7, sentry_key={request.secrets[KEY]}"
        try:
            with httpx.Client(
                timeout=10,
                transport=self.transport or http_transport(),
                follow_redirects=False,
            ) as client:
                response = client.post(
                    url,
                    headers={"X-Sentry-Auth": header},
                    json={"message": "Connection test", "level": "info"},
                )
        except httpx.HTTPError as error:
            if was_refused(error):
                raise AddressRefused from None
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        if response.status_code != 200:
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        return QueryResult(QueryStatus.SUCCEEDED, {"received": True})


@dataclass(frozen=True, slots=True)
class SentryConnector:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = (_BEFORE,)
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.REQUEST})
    live_capabilities: tuple[str, ...] = (ERRORS,)
    live_secrets: tuple[str, ...] = (KEY,)
    test_question: tuple[str, Mapping[str, object]] = (ERRORS, {})

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        return _Test(self.transport)

    def live_client(
        self,
        capability_id: str,
        *,
        config: Mapping[str, object],
        secrets: Mapping[str, str],
    ) -> Target:
        self.manifest.require_declares(capability_id)
        return Target(str(config["address"]), secrets[KEY])

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        if not secrets.get(KEY):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


PLUGIN: Final = SentryConnector()
