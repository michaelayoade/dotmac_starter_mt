"""Send one push message through Firebase Cloud Messaging (HTTP v1).

The service takes no idempotency key, so a message whose answer is lost is not
sent again: a person decides. The addresses the credential file names are not
used: both hosts are fixed here.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final

import httpx
import jwt
from dotmac_integration.retry import Outcome, OutcomeStatus
from dotmac_integration.spi import (
    ACCOUNT,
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

CONNECTOR_KEY: Final = "fcm"
SEND: Final = "messaging.send.v1"
#: The published contract this connector claims to implement (ADR-0024 10).
SEND_CONTRACT: Final = (
    "1002fc7c3bf3433ce0326e37154716122e2a3e517c6b26c45872fa5ffbbd2336"
)
API_HOST: Final = "fcm.googleapis.com"
SIGN_IN_HOST: Final = "oauth2.googleapis.com"
SIGN_IN_URL: Final = f"https://{SIGN_IN_HOST}/token"
SCOPE: Final = "https://www.googleapis.com/auth/firebase.messaging"
SERVICE_ACCOUNT: Final = "service_account"
#: A notification shows little more; the service's own limit is higher.
MAX_LENGTH: Final = 1000
_PROJECT: Final = r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$"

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
                "required": ["project_id"],
                "properties": {"project_id": {"type": "string", "pattern": _PROJECT}},
            },
            modes=frozenset({ConnectorMode.DELIVERY}),
            claims_contract_digest=SEND_CONTRACT,
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=SERVICE_ACCOUNT,
            description="The service account file of the Firebase project.",
        ),
    ),
    egress=EgressDeclaration(hosts=(SIGN_IN_HOST, API_HOST)),
)


def _no(status: OutcomeStatus, code: str, http: int | None = None) -> Outcome:
    return Outcome(
        status=status, error_code=code, error_detail=code, provider_status_code=http
    )


def _account(secret: object) -> tuple[str, str] | None:
    """``(email, private key)`` of the credential file, or None."""
    try:
        held = json.loads(str(secret or ""))
        found = str(held["client_email"]), str(held["private_key"])
    except (ValueError, KeyError, TypeError):
        return None
    return found if all(found) else None


def _assertion(email: str, key: str) -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "iss": email,
            "scope": SCOPE,
            "aud": SIGN_IN_URL,
            "iat": now,
            "exp": now + 600,
        },
        key,
        algorithm="RS256",
    )


@dataclass(frozen=True, slots=True)
class FcmSendHandler:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    timeout_seconds: float = 30.0

    def __call__(self, request: DispatchRequest) -> Outcome:
        account = _account(request.secrets.get(SERVICE_ACCOUNT))
        if account is None:
            return _no(OutcomeStatus.RETRYABLE, "password_missing")
        project = str(request.config.get("project_id") or "")
        if not re.fullmatch(_PROJECT, project):
            return _no(OutcomeStatus.TERMINAL, "configuration_invalid")
        params = request.payload.get("params")
        if request.payload.get("action") != "send_text" or not isinstance(
            params, Mapping
        ):
            return _no(OutcomeStatus.TERMINAL, "action_unsupported")
        to = str(params.get("recipient") or "")
        body = str(params.get("body") or "")
        if not to:
            return _no(OutcomeStatus.TERMINAL, "recipient_invalid")
        if not 0 < len(body) <= MAX_LENGTH:
            return _no(OutcomeStatus.TERMINAL, "message_length_invalid")
        try:
            signed = _assertion(*account)
        except (ValueError, TypeError, jwt.PyJWTError):
            return _no(OutcomeStatus.RETRYABLE, "authentication_rejected")
        with httpx.Client(
            timeout=self.timeout_seconds,
            transport=self.transport,
            follow_redirects=False,
        ) as client:
            token = self._token(client, signed)
            if isinstance(token, Outcome):
                return token
            return self._send(client, token, project, to, body)

    def _token(self, client: httpx.Client, signed: str) -> str | Outcome:
        """Nothing has been sent yet, so every failure here may be tried again."""
        try:
            response = client.post(
                SIGN_IN_URL,
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": signed,
                },
            )
            answer = response.json() if response.status_code == 200 else None
        except (httpx.RequestError, ValueError):
            return _no(OutcomeStatus.RETRYABLE, "provider_unreachable")
        token = answer.get("access_token") if isinstance(answer, Mapping) else None
        if not isinstance(token, str) or not token:
            return _no(
                OutcomeStatus.RETRYABLE,
                "authentication_rejected",
                response.status_code,
            )
        return token

    def _send(
        self, client: httpx.Client, token: str, project: str, to: str, body: str
    ) -> Outcome:
        try:
            response = client.post(
                f"https://{API_HOST}/v1/projects/{project}/messages:send",
                headers={"Authorization": f"Bearer {token}"},
                json={"message": {"token": to, "notification": {"body": body}}},
            )
        except httpx.ConnectError:
            return _no(OutcomeStatus.RETRYABLE, "provider_unreachable")
        except httpx.RequestError:
            return _no(OutcomeStatus.RECONCILIATION_REQUIRED, "answer_lost")
        http = response.status_code
        if http == 404:  # the app is gone from that phone
            return _no(OutcomeStatus.TERMINAL, "recipient_invalid", http)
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
        name = answer.get("name") if isinstance(answer, Mapping) else None
        return Outcome(
            status=OutcomeStatus.SUCCEEDED,
            provider_reference=name if isinstance(name, str) else None,
            provider_status_code=http,
        )


@dataclass(frozen=True, slots=True)
class FcmConnector:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.DELIVERY})
    message_channels = MappingProxyType({"push": SEND})
    channels = (Channel("push", "Push", ACCOUNT, max_length=MAX_LENGTH),)

    def handler_for(self, capability_id: str) -> CapabilityHandler:
        self.manifest.require_declares(capability_id)
        return FcmSendHandler(self.transport)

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
        if _account(secrets.get(SERVICE_ACCOUNT)) is None:
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


PLUGIN: Final = FcmConnector()
