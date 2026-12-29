"""Ask Paystack for a page on which a payer pays one amount.

Its own connector key, so a connection that starts payments needs no webhook
secret and cannot refund. Nothing here says money arrived: that is the
settlement observation's to say, under the reference sent from here.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Final

import httpx
from dotmac_integration.retry import Outcome, OutcomeStatus
from dotmac_integration.spi import (
    CapabilityDeclaration,
    CapabilityHandler,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    DispatchRequest,
    EgressDeclaration,
    QueryRequest,
    QueryResult,
    QueryStatus,
    RequestHandler,
    SecretBindingDeclaration,
    SpiRange,
)

from dotmac_connector_paystack.operations import exact_amount

CONNECTOR_KEY: Final = "paystack_checkout"
INTENT: Final = "payments.intent.v1"
#: Asked of the same connection that started the payment.
REFERENCE_STATUS: Final = "payments.reference.status.v1"
#: The published contract this connector claims to implement (ADR-0024 10).
INTENT_CONTRACT: Final = (
    "e0e17a4bfe68c0f89c15849e673cce4f47d4484a71df60c5610f19a7a3c2b067"
)
STATUS_CONTRACT: Final = (
    "5423baae003887d117ccb90fe20716943b16553343c6edeb85c88f3226fd1b65"
)
API_HOST: Final = "api.paystack.co"
#: What an answer about one reference carries.
STATUS_ANSWER_FIELDS: Final[Mapping[str, frozenset[str]]] = {
    REFERENCE_STATUS: frozenset(
        {
            "state",
            "paid_on",
            "provider_reference",
            "provider_status",
            "amount",
            "currency",
            "reference",
            "live",
            "paid_at",
        }
    )
}
API_SECRET_KEY: Final = "api_secret_key"
_REFERENCE: Final = re.compile(r"[A-Za-z0-9.=-]{1,100}")

#: As first declared: a connection pinned to it keeps resolving.
FIRST_MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.4,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=INTENT,
            config_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {},
            },
            modes=frozenset({ConnectorMode.DELIVERY}),
            claims_contract_digest=INTENT_CONTRACT,
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=API_SECRET_KEY, description="Paystack server secret."
        ),
    ),
    egress=EgressDeclaration(hosts=(API_HOST,)),
)


#: Live or test is entered with the connection; the secret key must be of that
#: kind, so test money can never pass for live.
_CONFIG: Final[dict[str, object]] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["mode"],
    "properties": {"mode": {"type": "string", "enum": ["live", "test"]}},
}

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a2",
    spi_range=SpiRange.parse(">=1.6,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=INTENT,
            config_schema=_CONFIG,
            modes=frozenset({ConnectorMode.DELIVERY}),
            claims_contract_digest=INTENT_CONTRACT,
        ),
        CapabilityDeclaration(
            capability_id=REFERENCE_STATUS,
            config_schema=_CONFIG,
            modes=frozenset({ConnectorMode.REQUEST}),
            claims_contract_digest=STATUS_CONTRACT,
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=API_SECRET_KEY, description="Paystack server secret."
        ),
    ),
    egress=EgressDeclaration(hosts=(API_HOST,)),
)


def _right_key(secret: object, config: Mapping[str, object]) -> bool:
    mode = config.get("mode")
    return (
        isinstance(secret, str)
        and mode in ("live", "test")
        and secret.startswith(f"sk_{mode}_")
    )


def _no(status: OutcomeStatus, code: str, http: int | None = None) -> Outcome:
    return Outcome(
        status=status, error_code=code, error_detail=code, provider_status_code=http
    )


def _body(payload: Mapping[str, object]) -> dict[str, object] | str:
    """The provider's request, or the code of what is wrong with the command."""
    reference = payload.get("intent_reference")
    if not isinstance(reference, str) or _REFERENCE.fullmatch(reference) is None:
        return "intent_reference_invalid"
    contact = payload.get("payer_contact")
    if not isinstance(contact, str) or "@" not in contact:
        return "payer_contact_required"
    places = payload.get("currency_minor_units")
    if not isinstance(places, int):
        return "currency_minor_units_required"
    try:
        minor = Decimal(str(payload.get("amount"))).scaleb(places)
    except InvalidOperation:
        return "amount_invalid"
    if not minor.is_finite() or minor <= 0 or minor != minor.to_integral_value():
        return "amount_invalid"
    body: dict[str, object] = {
        "reference": reference,
        "amount": int(minor),
        "currency": payload.get("currency"),
        "email": contact,
    }
    if payload.get("return_url"):
        body["callback_url"] = payload["return_url"]
    if payload.get("merchant_reference"):
        body["metadata"] = {"merchant_reference": payload["merchant_reference"]}
    return body


@dataclass(frozen=True, slots=True)
class PaystackCheckoutHandler:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    timeout_seconds: float = 30.0

    def __call__(self, request: DispatchRequest) -> Outcome:
        secret = request.secrets.get(API_SECRET_KEY)
        if not isinstance(secret, str) or not secret:
            return _no(OutcomeStatus.RETRYABLE, "password_missing")
        if not _right_key(secret, request.config):
            return _no(OutcomeStatus.TERMINAL, "key_is_not_of_that_mode")
        body = _body(request.payload)
        if isinstance(body, str):
            return _no(OutcomeStatus.TERMINAL, body)
        try:
            with httpx.Client(
                base_url=f"https://{API_HOST}",
                headers={"authorization": f"Bearer {secret}"},
                timeout=self.timeout_seconds,
                transport=self.transport,
                follow_redirects=False,
            ) as client:
                response = client.post("/transaction/initialize", json=body)
        except httpx.ConnectError:
            return _no(OutcomeStatus.RETRYABLE, "provider_unreachable")
        except httpx.RequestError:
            return _no(OutcomeStatus.RECONCILIATION_REQUIRED, "answer_lost")
        http = response.status_code
        if http == 429 or http >= 500:
            return _no(OutcomeStatus.RETRYABLE, "provider_retryable_response", http)
        try:
            answer = response.json()
        except ValueError:
            answer = None
        answer = answer if isinstance(answer, Mapping) else {}
        if "duplicate" in str(answer.get("message", "")).casefold():
            # An earlier attempt landed and its page is not known here.
            return _no(OutcomeStatus.RECONCILIATION_REQUIRED, "duplicate_reference")
        if http != 200 or answer.get("status") is not True:
            return _no(OutcomeStatus.TERMINAL, "provider_declined", http)
        data = answer.get("data")
        url = data.get("authorization_url") if isinstance(data, Mapping) else None
        if not isinstance(url, str) or not url.startswith("https://"):
            return _no(OutcomeStatus.RECONCILIATION_REQUIRED, "answer_unusable", http)
        return Outcome(
            status=OutcomeStatus.SUCCEEDED,
            provider_reference=str(body["reference"]),
            provider_status_code=http,
            result={"checkout_url": url},
        )


#: Paystack's words for where a transaction stands; another is not guessed.
_STATES: Final = {
    "success": "paid",
    **dict.fromkeys(("pending", "processing", "ongoing", "queued"), "under_way"),
    **dict.fromkeys(("failed", "abandoned", "reversed"), "failed"),
}


def _reference_answer(data: object) -> QueryResult:
    """Status, money, mode, day and reference; nothing of the payer."""
    if not isinstance(data, Mapping):
        return QueryResult(QueryStatus.MALFORMED_PROVIDER_RESPONSE)
    status, currency = data.get("status"), data.get("currency")
    reference, domain = data.get("reference"), data.get("domain")
    amount = exact_amount(data.get("amount"), allow_zero=True)
    paid_at = data.get("paid_at") or data.get("paidAt")
    if (
        not isinstance(status, str)
        or not isinstance(currency, str)
        or not isinstance(reference, str)
        or domain not in ("live", "test")
        or amount is None
    ):
        return QueryResult(QueryStatus.MALFORMED_PROVIDER_RESPONSE)
    return QueryResult(
        QueryStatus.SUCCEEDED,
        {
            "state": _STATES.get(status.casefold(), ""),
            "provider_status": status,
            "amount": amount,
            "currency": currency,
            "reference": reference,
            "provider_reference": str(data.get("id") or reference),
            "live": domain == "live",
            "paid_at": paid_at if isinstance(paid_at, str) else None,
            "paid_on": paid_at[:10] if isinstance(paid_at, str) else None,
        },
    )


@dataclass(frozen=True, slots=True)
class PaystackStatusHandler:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    timeout_seconds: float = 20.0

    def query(self, request: QueryRequest) -> QueryResult:
        secret = request.secrets.get(API_SECRET_KEY)
        if not _right_key(secret, request.config):
            return QueryResult(QueryStatus.UNAUTHORIZED_PROVIDER_SESSION)
        reference = request.payload.get("number")
        if not isinstance(reference, str) or not _REFERENCE.fullmatch(reference):
            return QueryResult(QueryStatus.INVALID_QUERY)
        try:
            with httpx.Client(
                base_url=f"https://{API_HOST}",
                headers={"authorization": f"Bearer {secret}"},
                timeout=self.timeout_seconds,
                transport=self.transport,
                follow_redirects=False,
            ) as client:
                response = client.get(f"/transaction/verify/{reference}")
            body = response.json()
        except httpx.TimeoutException:
            return QueryResult(QueryStatus.TIMEOUT)
        except (httpx.HTTPError, ValueError):
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        if not isinstance(body, Mapping):
            return QueryResult(QueryStatus.MALFORMED_PROVIDER_RESPONSE)
        if response.status_code != 200 or body.get("status") is not True:
            said = str(body.get("message", "")).casefold()
            if response.status_code in (400, 404) and "not found" in said:
                return QueryResult(QueryStatus.NOT_FOUND)
            if response.status_code in (401, 403):
                return QueryResult(QueryStatus.UNAUTHORIZED_PROVIDER_SESSION)
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        return _reference_answer(body.get("data"))


@dataclass(frozen=True, slots=True)
class PaystackCheckoutConnector:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = (FIRST_MANIFEST,)
    modes: frozenset[ConnectorMode] = frozenset(
        {ConnectorMode.DELIVERY, ConnectorMode.REQUEST}
    )
    payment_capabilities: tuple[str, ...] = (INTENT,)
    #: Passes its test on what was entered, and says it is not tested.
    check_capabilities: tuple[str, ...] = ()

    def handler_for(self, capability_id: str) -> CapabilityHandler:
        self.manifest.require_declares(capability_id)
        return PaystackCheckoutHandler(self.transport)

    answer_fields: Mapping[str, frozenset[str]] = field(
        default_factory=lambda: dict(STATUS_ANSWER_FIELDS)
    )

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        return PaystackStatusHandler(self.transport)

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        if not secrets.get(API_SECRET_KEY):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


CHECKOUT_PLUGIN: Final = PaystackCheckoutConnector()
