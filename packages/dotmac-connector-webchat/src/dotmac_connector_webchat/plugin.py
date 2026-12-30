"""The chat window on a company's website: which websites may show it.

It calls nothing outside and holds no password. Visitors' browsers come to the
integrator's visitor door, which reads the list kept here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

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
    SpiRange,
)

CONNECTOR_KEY: Final = "webchat"
VISITOR: Final = "messaging.visitor.v1"
#: The published contract this connector claims to implement (ADR-0024 10).
VISITOR_CONTRACT: Final = (
    "f19a8ee955a5f5e3c104da386c90e887b528931d214b69c7f0a368854bc577ae"
)
#: A website's scheme and host, without a path: what a browser calls its origin.
_WEBSITE: Final = r"^https://[A-Za-z0-9.-]{1,250}(:[0-9]{1,5})?$"

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.6,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=VISITOR,
            config_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "websites": {
                        "type": "array",
                        "maxItems": 20,
                        "items": {"type": "string", "pattern": _WEBSITE},
                    }
                },
            },
            modes=frozenset({ConnectorMode.REQUEST}),
            claims_contract_digest=VISITOR_CONTRACT,
        ),
    ),
    secret_bindings=(),
    egress=EgressDeclaration(hosts=()),
)


@dataclass(frozen=True, slots=True)
class _Test:
    """Nothing to reach outside: it says how many websites are listed."""

    def query(self, request: QueryRequest) -> QueryResult:
        listed = request.config.get("websites")
        count = len(listed) if isinstance(listed, list) else 0
        return QueryResult(QueryStatus.SUCCEEDED, {"websites": count})


@dataclass(frozen=True, slots=True)
class WebChatConnector:
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.REQUEST})
    test_question: tuple[str, Mapping[str, Any]] = (VISITOR, {})

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        return _Test()

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        return ()


PLUGIN: Final = WebChatConnector()
