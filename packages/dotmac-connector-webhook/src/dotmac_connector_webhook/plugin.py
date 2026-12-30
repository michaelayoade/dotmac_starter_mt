"""One event to one outside address: a signed ``POST`` over TLS.

The address is the connection's and is checked and pinned on every send; no
redirect is followed and the answer's body is not read. An address that is not
public is reached only inside the targets bound on the connection. The same
event keeps the same id on every attempt, so a receiver can ignore a repeat."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final
from urllib.parse import urlsplit

from dotmac_integration.checked_connection import (
    CheckedConnectionError,
    checked_post,
)
from dotmac_integration.retry import Outcome, OutcomeStatus
from dotmac_integration.spi import (
    CapabilityDeclaration,
    CapabilityHandler,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    DispatchRequest,
    EgressDeclaration,
    FleetPortRange,
    FleetTargetDeclaration,
    SecretBindingDeclaration,
    SpiRange,
    bound_network_targets,
)

CONNECTOR_KEY: Final = "webhook"
TELL: Final = "records.tell.v1"
#: The published contract this connector claims to implement (ADR-0024 10).
TELL_CONTRACT: Final = (
    "c45c9a35089106547067c07a94b66c03fa1a2b62416d3ca044a1edeacd2ef252"
)
SIGNING_SECRET: Final = "signing_secret"
_TIMEOUT: Final = 15.0

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.7,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=TELL,
            config_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["address"],
                "properties": {
                    "address": {
                        "type": "string",
                        "pattern": r"^https://[^\s?#@]{1,300}(\?[^\s#@]{0,300})?$",
                    },
                },
            },
            modes=frozenset({ConnectorMode.DELIVERY}),
            claims_contract_digest=TELL_CONTRACT,
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=SIGNING_SECRET,
            description="The secret each message is signed with.",
        ),
    ),
    egress=EgressDeclaration(hosts=()),
    fleet_targets=FleetTargetDeclaration(
        port_ranges=(
            FleetPortRange("tcp", 443, 443),
            FleetPortRange("tcp", 1024, 65535),
        )
    ),
)


def signature(secret: str, stamp: str, body: bytes) -> str:
    signed = stamp.encode() + b"." + body
    return "v1=" + hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()


def _no(status: OutcomeStatus, code: str, http: int | None = None) -> Outcome:
    return Outcome(
        status=status, error_code=code, error_detail=code, provider_status_code=http
    )


@dataclass(frozen=True, slots=True)
class _Send:
    post: Callable[..., object] = field(default=checked_post, repr=False)

    def __call__(self, request: DispatchRequest) -> Outcome:
        secret = request.secrets.get(SIGNING_SECRET)
        if not isinstance(secret, str) or not secret:
            return _no(OutcomeStatus.RETRYABLE, "password_missing")
        parts = urlsplit(str(request.config.get("address") or ""))
        if parts.scheme != "https" or not parts.hostname or parts.username:
            return _no(OutcomeStatus.TERMINAL, "address_not_secure")
        event_id = str(request.payload.get("id") or "")
        if not event_id:
            return _no(OutcomeStatus.TERMINAL, "event_without_id")
        body = json.dumps(dict(request.payload), separators=(",", ":")).encode()
        stamp = str(int(time.time()))
        path = parts.path or "/"
        try:
            response = self.post(
                bound_network_targets(request.config),
                parts.hostname,
                parts.port or 443,
                path=f"{path}?{parts.query}" if parts.query else path,
                headers={
                    "content-type": "application/json",
                    "webhook-id": event_id,
                    "webhook-timestamp": stamp,
                    "webhook-signature": signature(secret, stamp, body),
                },
                body=body,
                timeout=_TIMEOUT,
            )
        except CheckedConnectionError as error:
            status = (
                OutcomeStatus.RETRYABLE if error.retryable else OutcomeStatus.TERMINAL
            )
            return _no(status, error.code)
        http = response.status  # type: ignore[attr-defined]
        if 200 <= http < 300:
            return Outcome(
                status=OutcomeStatus.SUCCEEDED,
                provider_reference=event_id,
                provider_status_code=http,
            )
        # 409: the receiver ended this save for another's sake
        if http in (408, 409, 429) or http >= 500:
            return _no(OutcomeStatus.RETRYABLE, "receiver_not_ready", http)
        return _no(OutcomeStatus.TERMINAL, "receiver_refused", http)


@dataclass(frozen=True, slots=True)
class WebhookConnector:
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.DELIVERY})
    #: Nothing is sent to test: what was entered is accepted as not tested.
    check_capabilities: tuple[str, ...] = (TELL,)

    def range_ports(self, config: dict[str, object]) -> tuple[int, ...]:
        """The port the allowed address range is for: the address's own, else
        the scheme's usual one."""
        try:
            parts = urlsplit(str(config.get("address") or ""))
            port = parts.port
        except ValueError:  # not an address, or not a port number
            return ()
        if port is not None:
            return (port,)
        return (443,) if parts.scheme == "https" else ()

    def handler_for(self, capability_id: str) -> CapabilityHandler:
        self.manifest.require_declares(capability_id)
        return _Send()

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        if not secrets.get(SIGNING_SECRET):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


PLUGIN: Final = WebhookConnector()
