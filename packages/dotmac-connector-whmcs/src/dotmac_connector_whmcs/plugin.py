"""Translate authenticated WHMCS module outcomes into Integrator observations."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC
from typing import Final, Literal

from dotmac_integration.spi import (
    Acknowledgement,
    CapabilityDeclaration,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    EgressDeclaration,
    InboundEvent,
    IngressHandler,
    IngressRequest,
    SecretBindingDeclaration,
    SpiRange,
)
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

CAPABILITY_ID: Final = "sales.whmcs_provisioning.receive.v1"
SIGNING_SECRET: Final = "webhook_signing_secret"  # nosec B105
MAX_BODY_BYTES: Final = 4096
MAX_ID: Final = 2**63 - 1

MANIFEST: Final = ConnectorManifest(
    connector_key="whmcs",
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.3,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=CAPABILITY_ID,
            config_schema={"type": "object", "additionalProperties": False},
            claims_contract_digest=(
                "fc0b54edc381a26003de73ceab6277bdf59e4bd24846f8c237bea8d8503dafda"
            ),
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=SIGNING_SECRET, description="WHMCS webhook HMAC signing key."
        ),
    ),
    egress=EgressDeclaration(),
)


class _ProvisioningObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_id: int = Field(gt=0, le=MAX_ID, strict=True)
    service_id: int = Field(gt=0, le=MAX_ID, strict=True)
    product_id: int = Field(gt=0, le=MAX_ID, strict=True)
    outcome: Literal["succeeded", "failed"]
    occurred_at: AwareDatetime


def _header(headers: Mapping[str, str], name: str) -> str:
    values = [value for key, value in headers.items() if key.casefold() == name]
    return values[0] if len(values) == 1 else ""


class _WhmcsIngress:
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
    ) -> bool:
        secret = secrets.get(SIGNING_SECRET)
        delivery_id = _header(request.headers, "x-dotmac-delivery").strip()
        signature = _header(request.headers, "x-dotmac-signature")
        content_type = _header(request.headers, "content-type").split(";", 1)[0]
        if not (
            secret
            and 0 < len(delivery_id) <= 240
            and content_type.strip().casefold() == "application/json"
            and 0 < len(request.raw_body) <= MAX_BODY_BYTES
        ):
            return False
        signed = delivery_id.encode() + b"." + request.raw_body
        digest = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
        return hmac.compare_digest(signature.encode(), b"sha256=" + digest.encode())

    def normalize(
        self, request: IngressRequest, *, config: dict[str, object]
    ) -> tuple[tuple[InboundEvent, ...], Acknowledgement | None]:
        try:
            observation = _ProvisioningObservation.model_validate_json(request.raw_body)
        except ValidationError:
            raise ValueError("Invalid WHMCS provisioning observation") from None
        payload: dict[str, object] = observation.model_dump(mode="json")
        payload["occurred_at"] = observation.occurred_at.astimezone(UTC).isoformat(
            timespec="microseconds"
        )
        event = InboundEvent(
            provider_event_id=_header(request.headers, "x-dotmac-delivery").strip(),
            event_type=CAPABILITY_ID,
            payload=payload,
        )
        return (event,), Acknowledgement(
            body=b'{"status":"ok"}', media_type="application/json"
        )


@dataclass(frozen=True, slots=True)
class _WhmcsPlugin:
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.INGRESS})

    def ingress_handler_for(self, capability_id: str) -> IngressHandler:
        self.manifest.require_declares(capability_id)
        return _WhmcsIngress()

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        secret = secrets.get(SIGNING_SECRET)
        if not isinstance(secret, str) or not secret.strip():
            return (Diagnostic(ok=False, code="webhook_signing_secret_missing"),)
        return ()


PLUGIN: Final = _WhmcsPlugin()
