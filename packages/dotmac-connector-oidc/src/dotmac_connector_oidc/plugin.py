"""The requests of one outside sign-in provider (OpenID Connect).

The sign-in itself (PKCE, the token's signature and claims) is
``dotmac-auth-oidc``'s; this only carries its requests, to the provider entered
on the connections page, over verified HTTPS, without following redirects.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Final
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
    REFUSED,
    AddressRefused,
    http_transport,
    was_refused,
)

CONNECTOR_KEY: Final = "oidc"
SIGN_IN: Final = "identity.sign_in.v1"
#: The published contract this connector claims to implement (ADR-0024 10).
SIGN_IN_CONTRACT: Final = (
    "6f2f9afe1a0cae9d4ee8eca75cd312f2a5e825d3913006e1d10e8ee4663f3f96"
)
CLIENT_SECRET: Final = "client_secret"
#: A person is waiting.
TIMEOUT: Final = 10.0
_MAX_BYTES: Final = 512 * 1024

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.6,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=SIGN_IN,
            config_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["issuer", "client_id"],
                "properties": {
                    "issuer": {
                        "type": "string",
                        "pattern": r"^https://[^\s?#@]{1,300}$",
                    },
                    "client_id": {"type": "string", "minLength": 1, "maxLength": 300},
                },
            },
            modes=frozenset({ConnectorMode.REQUEST}),
            claims_contract_digest=SIGN_IN_CONTRACT,
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(name=CLIENT_SECRET, description="Client secret."),
    ),
    egress=EgressDeclaration(hosts=(), typed_address=True),
)
#: As connections made before it said so are pinned.
_BEFORE: Final = replace(MANIFEST, egress=EgressDeclaration(hosts=()))


class SignInUnavailable(ConnectionError):
    """The provider did not give a usable answer. The text is a fixed code."""


@dataclass(frozen=True, slots=True)
class SignInClient:
    issuer: str
    client_id: str
    client_secret: str = field(repr=False)
    transport: httpx.BaseTransport | None = field(default=None, repr=False)

    def _request(
        self, method: str, url: str, timeout: float, **given: Any
    ) -> dict[str, object]:
        if urlsplit(url).scheme != "https":
            raise SignInUnavailable("address_not_https")
        try:
            with httpx.Client(
                timeout=min(timeout, TIMEOUT),
                transport=self.transport or http_transport(),
                follow_redirects=False,
            ) as client:
                response = client.request(method, url, **given)
        except httpx.HTTPError as error:
            code = REFUSED if was_refused(error) else "provider_unreachable"
            raise SignInUnavailable(code) from None
        if response.status_code != 200 or len(response.content) > _MAX_BYTES:
            raise SignInUnavailable("provider_refused")
        try:
            answer = response.json()
        except ValueError:
            raise SignInUnavailable("answer_unusable") from None
        if not isinstance(answer, dict):
            raise SignInUnavailable("answer_unusable")
        return answer

    def get_json(self, url: str, *, timeout: float = TIMEOUT) -> dict[str, object]:
        return self._request("GET", url, timeout)

    def post_form(
        self,
        url: str,
        *,
        data: dict[str, str],
        auth: tuple[str, str] | None,
        timeout: float = TIMEOUT,
    ) -> dict[str, object]:
        return self._request("POST", url, timeout, data=data, auth=auth)


@dataclass(frozen=True, slots=True)
class _Test:
    """Reads the provider's discovery document. The secret is only proven by a
    real sign-in."""

    transport: httpx.BaseTransport | None = field(default=None, repr=False)

    def query(self, request: QueryRequest) -> QueryResult:
        issuer = str(request.config.get("issuer") or "")
        client = SignInClient(issuer, "", "", self.transport)
        try:
            found = client.get_json(
                issuer.rstrip("/") + "/.well-known/openid-configuration"
            )
        except SignInUnavailable as error:
            if str(error) == REFUSED:
                raise AddressRefused(REFUSED) from None
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        if found.get("issuer") != issuer:
            return QueryResult(QueryStatus.MALFORMED_PROVIDER_RESPONSE)
        return QueryResult(QueryStatus.SUCCEEDED, {"issuer": issuer})


@dataclass(frozen=True, slots=True)
class OidcConnector:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = (_BEFORE,)
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.REQUEST})
    live_capabilities: tuple[str, ...] = (SIGN_IN,)
    live_secrets: tuple[str, ...] = (CLIENT_SECRET,)
    test_question: tuple[str, Mapping[str, object]] = (SIGN_IN, {})

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        return _Test(self.transport)

    def live_client(
        self,
        capability_id: str,
        *,
        config: Mapping[str, object],
        secrets: Mapping[str, str],
    ) -> SignInClient:
        self.manifest.require_declares(capability_id)
        return SignInClient(
            str(config["issuer"]),
            str(config["client_id"]),
            secrets[CLIENT_SECRET],
            self.transport,
        )

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        if not secrets.get(CLIENT_SECRET):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


PLUGIN: Final = OidcConnector()
