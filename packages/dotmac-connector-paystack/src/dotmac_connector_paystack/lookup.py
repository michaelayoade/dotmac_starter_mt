"""Ask Paystack who holds an account, and which banks it knows.

Its own connector key, so a connection made for checking carries no webhook,
reconciliation or refund authority. Only the holder's name and the bank codes
come back.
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

CONNECTOR_KEY: Final = "paystack_lookup"
ACCOUNT_CHECK: Final = "bank.account.check.v1"
BANK_LIST: Final = "bank.list.v1"
VERSION: Final = "0.1.0a1"
#: The published contracts this connector claims to implement (ADR-0024 10).
CONTRACTS: Final = {
    ACCOUNT_CHECK: (
        "be9156d524b34f2b39c592169e512cc442ee2d798931fd7b0b2a7f8af6f2af4b"
    ),
    BANK_LIST: (
        "d45d73a273752c9afd971669b397f2cc1249929301310604dfef8a85b31d9147"
    ),
}
API_HOST: Final = "api.paystack.co"
API_SECRET_KEY: Final = "api_secret_key"
#: The one refusal that means the bank does not know the number. Every other
#: refusal leaves it unchecked.
_UNKNOWN_ACCOUNT: Final = "could not resolve account name"
_NUMBER: Final = re.compile(r"[0-9]{6,20}")
_BANK_CODE: Final = re.compile(r"[A-Za-z0-9-]{1,20}")

CONFIG_SCHEMA: Final[dict[str, object]] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"currency": {"type": "string", "pattern": "^[A-Z]{3}$"}},
}

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version=VERSION,
    spi_range=SpiRange.parse(">=1.6,<2.0"),
    capabilities=tuple(
        CapabilityDeclaration(
            capability_id=capability_id,
            config_schema=CONFIG_SCHEMA,
            modes=frozenset({ConnectorMode.REQUEST}),
            claims_contract_digest=CONTRACTS[capability_id],
        )
        for capability_id in (ACCOUNT_CHECK, BANK_LIST)
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=API_SECRET_KEY, description="Paystack server secret."
        ),
    ),
    egress=EgressDeclaration(hosts=(API_HOST,)),
)


def _failure(status_code: int) -> QueryResult:
    if status_code in (401, 403):
        return QueryResult(QueryStatus.UNAUTHORIZED_PROVIDER_SESSION)
    return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)


@dataclass(frozen=True, slots=True)
class PaystackLookupHandler:
    capability_id: str
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    timeout_seconds: float = 20.0

    def query(self, request: QueryRequest) -> QueryResult:
        secret = request.secrets.get(API_SECRET_KEY)
        if not isinstance(secret, str) or not secret:
            return QueryResult(QueryStatus.UNAUTHORIZED_PROVIDER_SESSION)
        if self.capability_id == BANK_LIST:
            path, params = "/bank", {}
            currency = request.config.get("currency")
            if isinstance(currency, str):
                params["currency"] = currency
        else:
            number = request.payload.get("number")
            bank = request.payload.get("bank_code")
            if (
                not isinstance(number, str)
                or _NUMBER.fullmatch(number) is None
                or not isinstance(bank, str)
                or _BANK_CODE.fullmatch(bank) is None
            ):
                return QueryResult(QueryStatus.INVALID_QUERY)
            path = "/bank/resolve"
            params = {"account_number": number, "bank_code": bank}
        try:
            with httpx.Client(
                base_url=f"https://{API_HOST}",
                headers={"authorization": f"Bearer {secret}"},
                timeout=self.timeout_seconds,
                transport=self.transport,
                follow_redirects=False,
            ) as client:
                response = client.get(path, params=params)
            body = response.json()
        except httpx.TimeoutException:
            return QueryResult(QueryStatus.TIMEOUT)
        except (httpx.HTTPError, ValueError):
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        if not isinstance(body, Mapping):
            return QueryResult(QueryStatus.MALFORMED_PROVIDER_RESPONSE)
        if response.status_code != 200 or body.get("status") is not True:
            said = str(body.get("message", "")).casefold()
            if (
                self.capability_id == ACCOUNT_CHECK
                and response.status_code == 422
                and said.startswith(_UNKNOWN_ACCOUNT)
            ):
                return QueryResult(QueryStatus.NOT_FOUND)
            return _failure(response.status_code)
        data = body.get("data")
        if self.capability_id == BANK_LIST:
            if not isinstance(data, list):
                return QueryResult(QueryStatus.MALFORMED_PROVIDER_RESPONSE)
            banks = [
                {"code": str(item["code"]), "name": str(item["name"])}
                for item in data
                if isinstance(item, Mapping) and item.get("code") and item.get("name")
            ]
            return QueryResult(QueryStatus.SUCCEEDED, {"banks": banks})
        name = data.get("account_name") if isinstance(data, Mapping) else None
        if not isinstance(name, str) or not name.strip():
            return QueryResult(QueryStatus.MALFORMED_PROVIDER_RESPONSE)
        return QueryResult(QueryStatus.SUCCEEDED, {"holder_name": name.strip()})


@dataclass(frozen=True, slots=True)
class PaystackLookupConnector:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.REQUEST})
    check_capabilities: tuple[str, ...] = (ACCOUNT_CHECK, BANK_LIST)
    #: A real read, used to test the key.
    test_question: tuple[str, Mapping[str, object]] = (BANK_LIST, {})
    answer_fields: Mapping[str, frozenset[str]] = field(
        default_factory=lambda: {
            ACCOUNT_CHECK: frozenset({"holder_name"}),
            BANK_LIST: frozenset({"banks"}),
        }
    )

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        return PaystackLookupHandler(capability_id, self.transport)

    def validate_connection(
        self,
        *,
        config: dict[str, object],
        secrets: dict[str, object],
    ) -> tuple[Diagnostic, ...]:
        if not secrets.get(API_SECRET_KEY):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


LOOKUP_PLUGIN: Final = PaystackLookupConnector()
