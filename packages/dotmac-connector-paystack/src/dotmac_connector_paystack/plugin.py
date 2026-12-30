"""Stateless authenticated Paystack translation: ingress, polling, refunds.

One distribution, three modes. INGRESS and POLL observe what the provider
says happened (settlements, and the outcome of a refund); DELIVERY performs the
refund command a product tells it to perform and the read that decides an
ambiguous one. The outbound half lives in
`dotmac_connector_paystack.operations` (wire translation, exact money and
outcome classification) and `dotmac_connector_paystack.delivery` (the SPI
adapter); this module owns webhook authentication, event normalization and the
versioned manifest that binds all of it together.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final

import httpx
from dotmac_integration.spi import (
    Acknowledgement,
    CapabilityDeclaration,
    CapabilityHandler,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    EgressDeclaration,
    FleetTargetDeclaration,
    InboundDisposition,
    InboundEvent,
    IngressHandler,
    IngressRequest,
    PollHandler,
    RequestHandler,
    SecretBindingDeclaration,
    SpiRange,
    VerificationResult,
)

from dotmac_connector_paystack.checkout import (
    REFERENCE_STATUS,
    STATUS_ANSWER_FIELDS,
    STATUS_CONTRACT,
    PaystackStatusHandler,
)
from dotmac_connector_paystack.delivery import (
    OUTBOUND_CAPABILITY_IDS,
    OUTBOUND_CONFIG_SCHEMA,
    PaystackDeliveryHandler,
)
from dotmac_connector_paystack.operations import (
    REFERENCE_RE,
    exact_amount,
)
from dotmac_connector_paystack.polling import PaystackPollHandler

CONNECTOR_KEY: Final = "paystack"
CAPABILITY_ID: Final = "payments.settlement.observation.v1"
VERSION: Final = "0.1.0a1"
# 0.1.0a2 IS published (peeled tag dotmac-connector-paystack-v0.1.0a2 ->
# 656ecebb05f24c11acda69a069d6fbe60d319f56). The refund slice adds a DELIVERY
# capability, per-capability modes and an SPI 1.4 floor — every one of them
# inside the manifest digest an installation adopts by — so it is declared as
# a3 rather than folded into a published contract. The exact a2
# manifest is preserved as SETTLEMENT_MANIFEST below.
SETTLEMENT_VERSION: Final = "0.1.0a2"
REFUND_VERSION: Final = "0.1.0a3"
CURRENT_VERSION: Final = "0.1.0a4"

SIGNATURE_HEADER: Final = "x-paystack-signature"
WEBHOOK_SIGNING_SECRET: Final = "webhook_signing_secret"
WEBHOOK_SIGNING_PREVIOUS_SECRET: Final = "webhook_signing_previous_secret"
API_SECRET_KEY: Final = "api_secret_key"
SIGNATURE_RE: Final[re.Pattern[str]] = re.compile(r"[0-9a-f]{128}")

ACKNOWLEDGEMENT: Final = Acknowledgement(body=b"")

CONFIG_SCHEMA: Final[dict[str, object]] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "reconcile_from": {"type": "string", "format": "date-time"},
        "page_size": {"type": "integer", "minimum": 1, "maximum": 100},
    },
}
LEGACY_CONFIG_SCHEMA: Final[dict[str, object]] = {
    "type": "object",
    "additionalProperties": False,
}

LEGACY_MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version=VERSION,
    spi_range=SpiRange.parse(">=1.3,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=CAPABILITY_ID,
            config_schema=LEGACY_CONFIG_SCHEMA,
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=WEBHOOK_SIGNING_SECRET,
            description="Primary HMAC-SHA512 exact-byte webhook signing key.",
        ),
        SecretBindingDeclaration(
            name=WEBHOOK_SIGNING_PREVIOUS_SECRET,
            required=False,
            description="Previous webhook signing key during bounded rotation.",
        ),
    ),
    egress=EgressDeclaration(),
)

#: The manifest 0.1.0a2 PUBLISHED, in the fields the digest is taken over: SPI
#: >=1.3, the single settlement-observation capability with no per-capability
#: modes, three secret bindings and the one API host. Retained so an
#: installation enabled against digest
#: 73ffecb65880c6b8bf5dec78ae33839f08f44bd4adcab061915727716a906c7a still
#: resolves to a known contract.
#:
#: The a2 `API_SECRET_KEY` description differed from a3's; description text is
#: documentation rather than policy and is deliberately outside the digest, so
#: the current wording is used here. Nothing else may be modernised — the outbound
#: capability id and the SPI floor are both inside it.
SETTLEMENT_MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version=SETTLEMENT_VERSION,
    spi_range=SpiRange.parse(">=1.3,<2.0"),
    capabilities=(CapabilityDeclaration(CAPABILITY_ID, CONFIG_SCHEMA),),
    secret_bindings=(
        SecretBindingDeclaration(
            name=WEBHOOK_SIGNING_SECRET,
            description="Primary HMAC-SHA512 exact-byte webhook signing key.",
        ),
        SecretBindingDeclaration(
            name=WEBHOOK_SIGNING_PREVIOUS_SECRET,
            required=False,
            description="Previous webhook signing key during bounded rotation.",
        ),
        SecretBindingDeclaration(
            name=API_SECRET_KEY,
            required=False,
            description="Paystack server secret for authenticated reconciliation I/O.",
        ),
    ),
    egress=EgressDeclaration(hosts=("api.paystack.co",)),
)

# Observation and command are declared as SEPARATE capabilities mapped to
# SEPARATE modes, which SPI 1.4's per-capability `modes` is what makes
# expressible. Conflating them would let a binding that only wanted to watch
# settlements arrive with the authority to move money — and would have
# conformance call the ingress factory for a delivery-only contract.
REFUND_MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version=REFUND_VERSION,
    spi_range=SpiRange.parse(">=1.4,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=CAPABILITY_ID,
            config_schema=CONFIG_SCHEMA,
            modes=frozenset({ConnectorMode.INGRESS, ConnectorMode.POLL}),
        ),
        *(
            CapabilityDeclaration(
                capability_id=capability_id,
                config_schema=OUTBOUND_CONFIG_SCHEMA,
                modes=frozenset({ConnectorMode.DELIVERY}),
            )
            for capability_id in OUTBOUND_CAPABILITY_IDS
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=WEBHOOK_SIGNING_SECRET,
            description="Primary HMAC-SHA512 exact-byte webhook signing key.",
        ),
        SecretBindingDeclaration(
            name=WEBHOOK_SIGNING_PREVIOUS_SECRET,
            required=False,
            description="Previous webhook signing key during bounded rotation.",
        ),
        SecretBindingDeclaration(
            name=API_SECRET_KEY,
            required=False,
            description=(
                "Paystack server secret for authenticated reconciliation and "
                "refund I/O; required when a poll or delivery capability is "
                "bound."
            ),
        ),
    ),
    egress=EgressDeclaration(hosts=("api.paystack.co",)),
)


#: a4: the connection that reads the list can itself be asked about one
#: reference, with the same key; live or test is entered for that alone. The
#: list names itself (SPI 1.8).
MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version=CURRENT_VERSION,
    spi_range=SpiRange.parse(">=1.8,<2.0"),
    capabilities=(
        *REFUND_MANIFEST.capabilities,
        CapabilityDeclaration(
            capability_id=REFERENCE_STATUS,
            config_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["mode"],
                "properties": {"mode": {"type": "string", "enum": ["live", "test"]}},
            },
            modes=frozenset({ConnectorMode.REQUEST}),
            claims_contract_digest=STATUS_CONTRACT,
        ),
    ),
    secret_bindings=REFUND_MANIFEST.secret_bindings,
    egress=REFUND_MANIFEST.egress,
    fleet_targets=FleetTargetDeclaration(),  # no traffic to anybody's devices
)


class PayloadInvalid(ValueError):
    """A verified body is not a JSON event this connector can traverse."""


def _material(secrets: Mapping[str, object], name: str) -> str | None:
    value = secrets.get(name)
    return value if isinstance(value, str) and value else None


def _one_header(headers: Mapping[str, str], name: str) -> str | None:
    matches = [value for key, value in headers.items() if key.casefold() == name]
    return matches[0] if len(matches) == 1 else None


def _mapping(value: object) -> Mapping[str, object] | None:
    return value if isinstance(value, Mapping) else None


def _text(value: object) -> str | None:
    if isinstance(value, str):
        # Provider identifiers, timestamps and status tokens are evidence.
        # Check emptiness without rewriting the value an operator must inspect.
        return value if value.strip() else None
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return None


def _parse(raw_body: bytes) -> Mapping[str, object]:
    try:
        value = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise PayloadInvalid("verified webhook body is not a JSON object") from None
    if not isinstance(value, Mapping):
        raise PayloadInvalid("verified webhook body is not a JSON object")
    return value


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def _identity(
    event_type: str,
    data: Mapping[str, object],
    event: Mapping[str, object],
) -> tuple[str, str]:
    provider_identity = (
        _text(data.get("id"))
        or _text(data.get("reference"))
        or _text(data.get("refund_reference"))
    )
    if provider_identity is not None:
        return (
            f"{event_type}:{provider_identity}",
            "derived_from_provider_fields",
        )
    digest = hashlib.sha256(_canonical(event)).hexdigest()[:32]
    return f"{event_type}:{digest}", "derived_from_event"


_UNDER_WAY = frozenset({"pending", "processing", "ongoing", "queued"})


def _provider_status(data: Mapping[str, object]) -> str | None:
    return _text(data.get("status"))


def _transport_evidence(
    *,
    event_type: str,
    data: Mapping[str, object],
    identity_source: str,
) -> dict[str, object]:
    evidence: dict[str, object] = {
        "provider_event_type": event_type,
        "identity_source": identity_source,
    }
    transaction_id = _text(data.get("id"))
    if transaction_id is not None:
        evidence["provider_transaction_id"] = transaction_id
    return evidence


def _record_only(
    *,
    identity: str,
    event_type: str,
    data: Mapping[str, object],
    identity_source: str,
    reason_code: str,
    normalized_type: str,
) -> InboundEvent:
    payload: dict[str, object] = {
        "capability_id": CAPABILITY_ID,
        "reason_code": reason_code,
        "transport_evidence": _transport_evidence(
            event_type=event_type,
            data=data,
            identity_source=identity_source,
        ),
    }
    status = _provider_status(data)
    if status is not None:
        payload["provider_status"] = status
    return InboundEvent(
        provider_event_id=identity,
        event_type=normalized_type,
        payload=payload,
        disposition=InboundDisposition.RECORD_ONLY,
    )


def _currency(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    code = value.strip().upper()
    return code if re.fullmatch(r"[A-Z]{3}", code) is not None else None


def _settlement_event(
    *,
    identity: str,
    event_type: str,
    data: Mapping[str, object],
    identity_source: str,
) -> InboundEvent:
    status = _provider_status(data)
    currency = _currency(data.get("currency"))
    amount = exact_amount(data.get("amount"), allow_zero=False)
    fee = exact_amount(data.get("fees", 0), allow_zero=True)
    occurred_at = (
        _text(data.get("paid_at"))
        or _text(data.get("transaction_date"))
        or _text(data.get("created_at"))
    )
    if (
        status is None
        or currency is None
        or amount is None
        or fee is None
        or occurred_at is None
    ):
        return _record_only(
            identity=identity,
            event_type=event_type,
            data=data,
            identity_source=identity_source,
            reason_code="settlement_shape_invalid",
            normalized_type="payments.settlement.malformed.v1",
        )

    observation_kind = "capture"
    if status.casefold() != "success":
        # Its own event: the later success carries the same transaction id.
        identity = f"{identity}:{status.casefold()}"
        if status.casefold() in _UNDER_WAY:
            observation_kind = "capture_pending"
    payload: dict[str, object] = {
        "capability_id": CAPABILITY_ID,
        "observation_kind": observation_kind,
        # Verbatim. A connector translates the wire event to an observation; it
        # does not map the provider's status into a billing lifecycle.
        "provider_status": status,
        "amount": {"amount": amount, "currency": currency},
        "provider_fee": {"amount": fee, "currency": currency},
        "occurred_at": occurred_at,
        "arrival_mode": "ingress",
        "confirmation_evidence": "connector_verified",
        "transport_evidence": _transport_evidence(
            event_type=event_type,
            data=data,
            identity_source=identity_source,
        ),
    }
    reference = _text(data.get("reference"))
    if reference is not None:
        payload["merchant_reference"] = reference
    return InboundEvent(
        provider_event_id=identity,
        event_type=CAPABILITY_ID,
        payload=payload,
    )


#: The refund webhook events this slice turns into an outcome observation, and
#: the provider status token and observation kind each one stands for. Closed:
#: ``refund.pending`` and ``refund.processing`` are in-flight and stay
#: record-only, and a dispute is deliberately NOT here (see CHANGELOG).
REFUND_EVENTS: Final[Mapping[str, tuple[str, str]]] = MappingProxyType(
    {
        "refund.processed": ("processed", "refund"),
        "refund.failed": ("failed", "refund_failed"),
    }
)


def _wire_amount(value: object) -> int | None:
    """A minor-unit amount: an integer, or a string of ASCII digits only."""
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _refund_event(
    *,
    identity: str,
    event_type: str,
    data: Mapping[str, object],
    identity_source: str,
) -> InboundEvent:
    expected_status, observation_kind = REFUND_EVENTS[event_type]
    status = _provider_status(data)
    currency = _currency(data.get("currency"))
    amount = exact_amount(_wire_amount(data.get("amount")), allow_zero=False)
    if (
        currency is None
        or amount is None
        or (status is not None and status.casefold() != expected_status)
    ):
        return _record_only(
            identity=identity,
            event_type=event_type,
            data=data,
            identity_source=identity_source,
            reason_code="refund_shape_invalid",
            normalized_type="payments.provider_event.recorded.v1",
        )
    payload: dict[str, object] = {
        "capability_id": CAPABILITY_ID,
        "observation_kind": observation_kind,
        # Verbatim when the provider sent one; otherwise the status the event
        # name itself asserts. Never mapped into a billing lifecycle.
        "provider_status": status if status is not None else expected_status,
        "amount": {"amount": amount, "currency": currency},
        "arrival_mode": "ingress",
        "confirmation_evidence": "connector_verified",
        "transport_evidence": _transport_evidence(
            event_type=event_type,
            data=data,
            identity_source=identity_source,
        ),
    }
    occurred_at = (
        _text(data.get("refunded_at"))
        or _text(data.get("processed_at"))
        or _text(data.get("createdAt"))
        or _text(data.get("created_at"))
    )
    if occurred_at is not None:
        payload["occurred_at"] = occurred_at
    transaction = _text(data.get("transaction_reference"))
    if transaction is not None:
        payload["merchant_reference"] = transaction
    provider_refund = _text(data.get("refund_reference"))
    if provider_refund is not None:
        payload["provider_refund_reference"] = provider_refund
    # The handle that ties the outcome to the instruction: the reference
    # `refund` stamped into `merchant_note`. The shape check is only a SHAPE
    # check: a hand-typed note that happens to fit it (for example
    # `customer-requested-refund`) becomes a `refund_reference` too. The
    # consumer therefore matches it against its own instruction references and
    # PARKS an unknown one (never discards it, never applies it). Without a
    # fitting note the observation is still emitted and parks unmatched.
    note = _text(data.get("merchant_note"))
    if note is not None and REFERENCE_RE.fullmatch(note) is not None:
        payload["refund_reference"] = note
    return InboundEvent(
        provider_event_id=identity,
        event_type=CAPABILITY_ID,
        payload=payload,
    )


class PaystackIngressHandler:
    """Exact-byte authentication and provider-neutral event translation."""

    def challenge(
        self,
        request: IngressRequest,
        *,
        config: dict[str, object],
        secrets: dict[str, str],
    ) -> Acknowledgement | None:
        del request, config, secrets
        return None

    def verify(
        self,
        request: IngressRequest,
        *,
        config: dict[str, object],
        secrets: dict[str, str],
    ) -> VerificationResult:
        del config
        supplied = _one_header(request.headers, SIGNATURE_HEADER)
        if supplied is None or SIGNATURE_RE.fullmatch(supplied) is None:
            return VerificationResult(accepted=False)
        primary = _material(secrets, WEBHOOK_SIGNING_SECRET)
        if primary is None:
            return VerificationResult(accepted=False)
        active = tuple(
            material
            for material in (
                primary,
                _material(secrets, WEBHOOK_SIGNING_PREVIOUS_SECRET),
            )
            if material is not None
        )
        matched: list[int] = []
        for position, material in enumerate(active):
            expected = hmac.new(
                material.encode(), request.raw_body, hashlib.sha512
            ).hexdigest()
            if hmac.compare_digest(expected, supplied):
                matched.append(position)
        return VerificationResult(
            accepted=bool(matched),
            matched_secret_positions=tuple(matched),
        )

    def normalize(
        self,
        request: IngressRequest,
        *,
        config: dict[str, object],
    ) -> tuple[tuple[InboundEvent, ...], Acknowledgement | None]:
        del config
        event = _parse(request.raw_body)
        event_type = _text(event.get("event")) or "unknown"
        data = _mapping(event.get("data")) or {}
        identity, identity_source = _identity(event_type, data, event)
        if event_type == "charge.success":
            normalized = _settlement_event(
                identity=identity,
                event_type=event_type,
                data=data,
                identity_source=identity_source,
            )
        elif event_type in REFUND_EVENTS:
            normalized = _refund_event(
                identity=identity,
                event_type=event_type,
                data=data,
                identity_source=identity_source,
            )
        elif event_type in ("charge.dispute.create", "charge.dispute.resolve"):
            normalized = _dispute_event(
                identity=identity,
                event_type=event_type,
                data=data,
                identity_source=identity_source,
            )
        else:
            normalized = _record_only(
                identity=identity,
                event_type=event_type,
                data=data,
                identity_source=identity_source,
                reason_code="event_not_in_ingress_slice",
                normalized_type="payments.provider_event.recorded.v1",
            )
        return (normalized,), ACKNOWLEDGEMENT


def _dispute_event(
    *,
    identity: str,
    event_type: str,
    data: Mapping[str, object],
    identity_source: str,
) -> InboundEvent:
    """A dispute, opened or ended, is told so that a person looks; it moves
    nothing."""
    transaction = _mapping(data.get("transaction")) or {}
    currency = _currency(transaction.get("currency") or data.get("currency"))
    amount = exact_amount(_wire_amount(transaction.get("amount")), allow_zero=False)
    reference = _text(transaction.get("reference"))
    if currency is None or amount is None or reference is None:
        return _record_only(
            identity=identity,
            event_type=event_type,
            data=data,
            identity_source=identity_source,
            reason_code="dispute_shape_invalid",
            normalized_type="payments.provider_event.recorded.v1",
        )
    payload: dict[str, object] = {
        "capability_id": CAPABILITY_ID,
        "observation_kind": (
            "dispute_ended" if event_type == "charge.dispute.resolve" else "dispute"
        ),
        # an ended one says how: it may have taken the money back
        "provider_status": _text(data.get("resolution"))
        or _provider_status(data)
        or "disputed",
        "amount": {"amount": amount, "currency": currency},
        "merchant_reference": reference,
        "arrival_mode": "ingress",
        "confirmation_evidence": "connector_verified",
        "transport_evidence": _transport_evidence(
            event_type=event_type,
            data=data,
            identity_source=identity_source,
        ),
    }
    # the dispute's own id: the same one opened and ended
    dispute = data.get("id")
    if isinstance(dispute, int | str) and str(dispute).strip():
        payload["provider_dispute_reference"] = str(dispute).strip()[:100]
    return InboundEvent(
        provider_event_id=identity,
        event_type=CAPABILITY_ID,
        payload=payload,
    )


def _poll_event(data: Mapping[str, object]) -> InboundEvent:
    event_type = "transaction.reconciled"
    identity, source = _identity(event_type, data, data)
    # seen "abandoned" first and "success" later are two sightings, not one
    identity = f"{identity}:{_provider_status(data) or 'unknown'}"
    return _settlement_event(
        identity=identity,
        event_type=event_type,
        data=data,
        identity_source=source,
    )


@dataclass(frozen=True, slots=True)
class PaystackConnector:
    """One independently released Paystack ingress and poll plugin."""

    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    timeout_seconds: float = 30.0
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = (
        LEGACY_MANIFEST,
        SETTLEMENT_MANIFEST,
        REFUND_MANIFEST,
    )
    modes: frozenset[ConnectorMode] = frozenset(
        {
            ConnectorMode.INGRESS,
            ConnectorMode.POLL,
            ConnectorMode.DELIVERY,
            ConnectorMode.REQUEST,
        }
    )
    answer_fields: Mapping[str, frozenset[str]] = field(
        default_factory=lambda: dict(STATUS_ANSWER_FIELDS)
    )

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        if capability_id != REFERENCE_STATUS:
            raise ValueError(f"{capability_id!r} is not a request capability")
        return PaystackStatusHandler(self.transport)

    def ingress_handler_for(self, capability_id: str) -> IngressHandler:
        self.manifest.require_declares(capability_id)
        return PaystackIngressHandler()

    def poll_handler_for(self, capability_id: str) -> PollHandler:
        self.manifest.require_declares(capability_id)
        return PaystackPollHandler(_poll_event, self.transport, self.timeout_seconds)

    def handler_for(self, capability_id: str) -> CapabilityHandler:
        self.manifest.require_declares(capability_id)
        return PaystackDeliveryHandler(capability_id, self.transport)

    def validate_connection(
        self,
        *,
        config: dict[str, object],
        secrets: dict[str, object],
    ) -> tuple[Diagnostic, ...]:
        # `reconcile_from` marks a poll configuration and `timeout_seconds` a
        # refund (delivery) one; both authenticate with the server secret, so an
        # installation configured for either without it is refused before it is
        # ever enabled rather than at the first dispatch.
        needs_api_secret = any(
            name in config for name in ("reconcile_from", "timeout_seconds", "mode")
        )
        if needs_api_secret and _material(secrets, API_SECRET_KEY) is None:
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        if _material(secrets, WEBHOOK_SIGNING_SECRET) is None:
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


PLUGIN: Final = PaystackConnector()
