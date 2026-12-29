"""What ZeptoMail calls in to say about a message sent through it.

The provider signs the ``eventData`` it posts. Nothing is kept from a call whose
signature is wrong, and nothing but our own id of the message and what became of
it is kept from one that is right: no address. A repeated call counts once. The
format is the one today's Sub reads; a real test message proves it before a
company relies on it.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final
from urllib.parse import parse_qs, unquote
from uuid import UUID

from dotmac_integration.spi import (
    Acknowledgement,
    CapabilityDeclaration,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    EgressDeclaration,
    FleetTargetDeclaration,
    InboundEvent,
    IngressHandler,
    IngressRequest,
    SecretBindingDeclaration,
    SpiRange,
    VerificationResult,
)

CONNECTOR_KEY: Final = "zeptomail_reports"
CAPABILITY: Final = "mail.delivery.observation.v1"
#: The published contract this connector claims to implement (ADR-0024 10).
CONTRACT: Final = "8dd31b523d046976b2971c59ae0a06b0a1d9d82eb28a916c236f7bf299705259"
BINDING: Final = "webhook_key"
SIGNATURE_HEADER: Final = "producer-signature"
#: The signed time may be this far from now.
_TOLERANCE_SECONDS: Final = 300
#: A soft bounce is tried again by the provider: it says nothing yet.
_SAID: Final = {"hardbounce": "bounced", "delivered": "delivered"}

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.7,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=CAPABILITY,
            config_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["server"],
                "properties": {
                    # the server the mail connection sends by
                    "server": {"type": "string", "minLength": 1, "maxLength": 253},
                },
            },
            modes=frozenset({ConnectorMode.INGRESS}),
            claims_contract_digest=CONTRACT,
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=BINDING, description="The key the provider signs its calls with."
        ),
    ),
    egress=EgressDeclaration(hosts=()),
    # nothing is connected to: the provider calls in
    fleet_targets=FleetTargetDeclaration(port_ranges=()),
)


def _event_data(raw_body: bytes) -> str | None:
    try:
        form = parse_qs(raw_body.decode("utf-8"), keep_blank_values=True)
    except (UnicodeDecodeError, ValueError):
        return None
    values = form.get("eventData") or form.get("event_data")
    return values[0] if values else None


def _signature(headers: Mapping[str, str]) -> dict[str, str]:
    found = [v for k, v in headers.items() if k.lower() == SIGNATURE_HEADER]
    if len(found) != 1:
        return {}
    return {
        key.strip(): unquote(value.strip())
        for key, sep, value in (part.partition("=") for part in found[0].split(";"))
        if sep
    }


def _fact(data: str) -> tuple[str, str] | None:
    """``(our id of the message, what became of it)``, or nothing to keep."""
    try:
        said = json.loads(data)
        event = str(said["event_name"])
        reference = UUID(str(said["event_message"]["email_info"]["client_reference"]))
    except (KeyError, TypeError, ValueError):
        return None
    status = _SAID.get("".join(c for c in event.lower() if c.isalpha()))
    return None if status is None else (str(reference), status)


@dataclass(frozen=True, slots=True)
class ReportIngressHandler:
    def challenge(
        self,
        request: IngressRequest,
        *,
        config: dict[str, object],
        secrets: dict[str, str],
    ) -> Acknowledgement | None:
        return None

    def verify(
        self,
        request: IngressRequest,
        *,
        config: dict[str, object],
        secrets: dict[str, str],
    ) -> VerificationResult:
        refused = VerificationResult(accepted=False)
        key, data = secrets.get(BINDING), _event_data(request.raw_body)
        signed = _signature(request.headers)
        if not key or data is None or signed.get("s-algorithm") != "HmacSHA256":
            return refused
        try:
            received = base64.b64decode(signed["s"], validate=True)
            at = datetime.fromtimestamp(int(signed["ts"]) / 1000, tz=UTC)
        except (KeyError, ValueError, OverflowError, OSError, binascii.Error):
            return refused
        if abs((datetime.now(UTC) - at).total_seconds()) > _TOLERANCE_SECONDS:
            return refused
        expected = hmac.new(key.encode(), data.encode(), hashlib.sha256).digest()
        return VerificationResult(accepted=hmac.compare_digest(received, expected))

    def normalize(
        self, request: IngressRequest, *, config: dict[str, object]
    ) -> tuple[tuple[InboundEvent, ...], Acknowledgement | None]:
        data = _event_data(request.raw_body)
        fact = None if data is None else _fact(data)
        if data is None or fact is None:
            return (), None
        event = InboundEvent(
            # of the signed part only: a repeat with another time is the same
            provider_event_id=hashlib.sha256(data.encode()).hexdigest(),
            event_type=CAPABILITY,
            payload={
                "capability_id": CAPABILITY,
                "reference": fact[0],
                "status": fact[1],
            },
        )
        return (event,), None


class ZeptoMailReports:
    """Switched on by making its connection; there is none until a person does."""

    report_event_types: tuple[str, ...] = (CAPABILITY,)
    #: Whose messages the reports are about, and which of those connections.
    reports_for: str = "smtp"
    reports_server: str = "server"
    reports_host: str = "host"
    #: The reference is our own id of the message.
    reports_our_id: bool = True

    def untested_because(self, config: Mapping[str, object]) -> str:
        return (
            "Not tested: ZeptoMail only calls in; the first signed report proves "
            "the key"
        )

    @property
    def manifest(self) -> ConnectorManifest:
        return MANIFEST

    @property
    def historical_manifests(self) -> tuple[ConnectorManifest, ...]:
        return ()

    @property
    def modes(self) -> frozenset[ConnectorMode]:
        return frozenset({ConnectorMode.INGRESS})

    def ingress_handler_for(self, capability_id: str) -> IngressHandler:
        self.manifest.require_declares(capability_id)
        return ReportIngressHandler()

    def delivery_report(
        self, event_type: str, payload: Mapping[str, object]
    ) -> tuple[str, str] | None:
        reference, status = payload.get("reference"), payload.get("status")
        if not isinstance(reference, str) or status not in _SAID.values():
            return None
        return reference, str(status)

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        if not secrets.get(BINDING):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


PLUGIN: Final = ZeptoMailReports()
