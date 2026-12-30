"""Ask Remita what one payment reference has come to.

Its own connector key: the polling connector reads a fixed list kept in its
settings, which an organisation's page cannot hold. The provider's status is
kept as written and read here into ``state``: no other module reads its codes.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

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

from dotmac_connector_remita.plugin import (
    _RRR,
    API_KEY,
    DEMO_HOST,
    LIVE_HOST,
    RemitaError,
    RemitaPollHandler,
    RemitaRequestError,
    _Config,
)

CONNECTOR_KEY: Final = "remita_lookup"
REFERENCE_STATUS: Final = "payments.reference.status.v1"
#: The published contract this connector claims to implement (ADR-0024 10).
STATUS_CONTRACT: Final = (
    "5423baae003887d117ccb90fe20716943b16553343c6edeb85c88f3226fd1b65"
)
_ANSWER: Final = ("provider_status", "amount", "currency")
#: Remita's code for a completed payment. Its other codes are not read as
#: anything: nothing here is guessed.
_PAID: Final = "00"
_DAY: Final = re.compile(r"\d{4}-\d{2}-\d{2}")


def _answer(
    said: Mapping[str, object], reference: str, live: bool
) -> dict[str, object]:
    when = str(said.get("provider_payment_date") or "")
    day = _DAY.match(when)
    return {
        **{name: said[name] for name in _ANSWER if name in said},
        "state": "paid" if said.get("provider_status") == _PAID else "",
        "reference": reference,
        "provider_reference": str(said.get("provider_transaction_id") or reference),
        "live": live,
        # an instant only where Remita names its zone; the day as it wrote it
        "paid_at": when or None,
        "paid_on": day.group() if day else None,
    }


MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.6,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=REFERENCE_STATUS,
            config_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["merchant_id", "environment"],
                "properties": {
                    "merchant_id": {
                        "type": "string",
                        "pattern": r"^[A-Za-z0-9_-]{1,160}$",
                    },
                    "environment": {"type": "string", "enum": ["demo", "live"]},
                },
            },
            modes=frozenset({ConnectorMode.REQUEST}),
            claims_contract_digest=STATUS_CONTRACT,
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=API_KEY,
            description="Remita API key used only to derive request authentication.",
        ),
    ),
    egress=EgressDeclaration(hosts=(DEMO_HOST, LIVE_HOST)),
)


@dataclass(frozen=True, slots=True)
class RemitaLookupHandler:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)

    def query(self, request: QueryRequest) -> QueryResult:
        key = request.secrets.get(API_KEY)
        merchant = request.config.get("merchant_id")
        if not isinstance(key, str) or not key or not isinstance(merchant, str):
            return QueryResult(QueryStatus.UNAUTHORIZED_PROVIDER_SESSION)
        reference = request.payload.get("number")
        if not isinstance(reference, str) or _RRR.fullmatch(reference) is None:
            return QueryResult(QueryStatus.INVALID_QUERY)
        host = LIVE_HOST if request.config.get("environment") == "live" else DEMO_HOST
        try:
            event = RemitaPollHandler(self.transport)._status(
                _Config(merchant, host, (reference,)), reference, key
            )
        except RemitaRequestError as exc:
            if exc.code == "authentication_rejected":
                return QueryResult(QueryStatus.UNAUTHORIZED_PROVIDER_SESSION)
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        except RemitaError:
            return QueryResult(QueryStatus.MALFORMED_PROVIDER_RESPONSE)
        return QueryResult(
            QueryStatus.SUCCEEDED,
            _answer(
                event.payload, reference, request.config.get("environment") == "live"
            ),
        )


@dataclass(frozen=True, slots=True)
class RemitaLookupConnector:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.REQUEST})
    check_capabilities: tuple[str, ...] = (REFERENCE_STATUS,)

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        return RemitaLookupHandler(self.transport)

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        # A status is asked about a real reference, so none is asked to test.
        if not secrets.get(API_KEY):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


LOOKUP_PLUGIN: Final = RemitaLookupConnector()
