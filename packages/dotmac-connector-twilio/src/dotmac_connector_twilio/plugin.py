"""Send one SMS through Twilio.

Twilio takes no idempotency key, so a request whose answer is lost is not sent
again: a person decides.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final

import httpx
from dotmac_integration.retry import Outcome, OutcomeStatus
from dotmac_integration.spi import (
    PHONE,
    CapabilityDeclaration,
    CapabilityHandler,
    Channel,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    DispatchRequest,
    EgressDeclaration,
    SecretBindingDeclaration,
    SpiRange,
)

CONNECTOR_KEY: Final = "twilio"
SEND: Final = "messaging.send.v1"
#: The published contract this connector claims to implement (ADR-0024 10).
SEND_CONTRACT: Final = (
    "1002fc7c3bf3433ce0326e37154716122e2a3e517c6b26c45872fa5ffbbd2336"
)
API_HOST: Final = "api.twilio.com"
AUTH_TOKEN: Final = "auth_token"
#: The provider's limit for one message.
MAX_LENGTH: Final = 1600
_ACCOUNT: Final = r"^AC[0-9a-f]{32}$"
#: A number in international form, or a messaging service.
_SENDER: Final = r"^(\+[0-9]{6,15}|[A-Za-z0-9 ]{1,11}|MG[0-9a-f]{32})$"
_RECIPIENT: Final = re.compile(r"\+?[0-9]{6,15}")

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.4,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=SEND,
            config_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["account_sid", "sender"],
                "properties": {
                    "account_sid": {"type": "string", "pattern": _ACCOUNT},
                    "sender": {"type": "string", "pattern": _SENDER},
                },
            },
            modes=frozenset({ConnectorMode.DELIVERY}),
            claims_contract_digest=SEND_CONTRACT,
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(name=AUTH_TOKEN, description="Twilio auth token."),
    ),
    egress=EgressDeclaration(hosts=(API_HOST,)),
)


def _no(status: OutcomeStatus, code: str, http: int | None = None) -> Outcome:
    return Outcome(
        status=status, error_code=code, error_detail=code, provider_status_code=http
    )


@dataclass(frozen=True, slots=True)
class TwilioSendHandler:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    timeout_seconds: float = 30.0

    def __call__(self, request: DispatchRequest) -> Outcome:
        token = request.secrets.get(AUTH_TOKEN)
        if not isinstance(token, str) or not token:
            return _no(OutcomeStatus.RETRYABLE, "password_missing")
        account = str(request.config.get("account_sid") or "")
        sender = str(request.config.get("sender") or "")
        if not re.fullmatch(_ACCOUNT, account) or not sender:
            return _no(OutcomeStatus.TERMINAL, "configuration_invalid")
        params = request.payload.get("params")
        if request.payload.get("action") != "send_text" or not isinstance(
            params, Mapping
        ):
            return _no(OutcomeStatus.TERMINAL, "action_unsupported")
        to = str(params.get("recipient") or "").replace(" ", "")
        body = str(params.get("body") or "")
        if not _RECIPIENT.fullmatch(to):
            return _no(OutcomeStatus.TERMINAL, "recipient_invalid")
        if not 0 < len(body) <= MAX_LENGTH:
            return _no(OutcomeStatus.TERMINAL, "message_length_invalid")
        data = {"To": to, "Body": body}
        data["MessagingServiceSid" if sender.startswith("MG") else "From"] = sender
        try:
            with httpx.Client(
                base_url=f"https://{API_HOST}",
                auth=(account, token),
                timeout=self.timeout_seconds,
                transport=self.transport,
                follow_redirects=False,
            ) as client:
                response = client.post(
                    f"/2010-04-01/Accounts/{account}/Messages.json", data=data
                )
        except httpx.ConnectError:
            return _no(OutcomeStatus.RETRYABLE, "provider_unreachable")
        except httpx.RequestError:
            return _no(OutcomeStatus.RECONCILIATION_REQUIRED, "answer_lost")
        http = response.status_code
        if http == 429:
            return _no(OutcomeStatus.RETRYABLE, "rate_limited", http)
        if http >= 500:
            return _no(OutcomeStatus.RECONCILIATION_REQUIRED, "answer_lost", http)
        if http in (401, 403):
            return _no(OutcomeStatus.RETRYABLE, "authentication_rejected", http)
        if http >= 300:
            return _no(OutcomeStatus.TERMINAL, "provider_declined", http)
        try:
            answer = response.json()
        except ValueError:
            answer = None
        sid = answer.get("sid") if isinstance(answer, Mapping) else None
        return Outcome(
            status=OutcomeStatus.SUCCEEDED,
            provider_reference=sid if isinstance(sid, str) else None,
            provider_status_code=http,
        )


@dataclass(frozen=True, slots=True)
class TwilioConnector:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.DELIVERY})
    message_channels = MappingProxyType({"sms": SEND})
    # Twilio takes up to 1,600 characters; no delivery report is read here
    channels = (
        Channel(
            "sms", "SMS", PHONE, marketing=True, max_length=1600, costs_money=True
        ),
    )

    def handler_for(self, capability_id: str) -> CapabilityHandler:
        self.manifest.require_declares(capability_id)
        return TwilioSendHandler(self.transport)

    def message_command(
        self, channel: str, message: Mapping[str, object]
    ) -> dict[str, object]:
        return {
            "action": "send_text",
            "params": {"recipient": message["address"], "body": message["text"]},
        }

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        if not secrets.get(AUTH_TOKEN):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


PLUGIN: Final = TwilioConnector()
