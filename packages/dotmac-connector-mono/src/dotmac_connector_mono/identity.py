"""Ask Mono whether a national identification number fits a name and a date.

Its own connector key, so a connection made for this reads no bank account.
What the provider knows about the person is compared here and dropped: only
"fits" or "does not fit" for each thing asked leaves this module.

The answer's field names are those of Mono's public NIN lookup guide
(docs.mono.co/docs/lookup/nin-lookup, read 26 December 2026). The format of
the birth date is not confirmed there; an answer without a readable field that
was asked about is refused.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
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

CONNECTOR_KEY: Final = "mono_identity"
IDENTITY_CHECK: Final = "identity.check.v1"
VERSION: Final = "0.1.0a1"
#: The published contract this connector claims to implement (ADR-0024 10).
CHECK_CONTRACT: Final = (
    "9832ddb028d0c38e57d80ad8204f6fc4a9ae02b616729739d68db9684bcb32ac"
)
API_HOST: Final = "api.withmono.com"
API_SECRET_KEY: Final = "api_secret_key"
_NUMBER: Final = re.compile(r"[0-9]{11}")
#: What is asked -> the names the provider may give it.
_NAMES: Final = {"first_name": "firstname", "last_name": "surname"}
_BIRTH: Final = "birthdate"
#: Unconfirmed: which of these the provider writes.
_DATE_FORMS: Final = ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y")

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version=VERSION,
    spi_range=SpiRange.parse(">=1.6,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=IDENTITY_CHECK,
            config_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {},
            },
            modes=frozenset({ConnectorMode.REQUEST}),
            claims_contract_digest=CHECK_CONTRACT,
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=API_SECRET_KEY,
            description="Mono app secret sent in the mono-sec-key header.",
        ),
    ),
    egress=EgressDeclaration(hosts=(API_HOST,)),
)


def _bare(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value))
    return "".join(c for c in text if c.isalnum()).casefold()


def _date(value: object) -> date | None:
    for form in _DATE_FORMS:
        try:
            return datetime.strptime(str(value), form).date()
        except ValueError:
            continue
    return None


def _compare(
    asked: Mapping[str, object], known: Mapping[str, object]
) -> dict[str, bool] | None:
    """Fits or not for each thing asked; None if the answer lacks one of them."""
    matches: dict[str, bool] = {}
    for name, theirs in _NAMES.items():
        if asked.get(name):
            value = known.get(theirs)
            if not value:
                return None
            matches[name] = _bare(asked[name]) == _bare(value)
    if asked.get("date_of_birth"):
        born = _date(known.get(_BIRTH))
        if born is None:
            return None
        matches["date_of_birth"] = born == _date(asked["date_of_birth"])
    return matches or None


@dataclass(frozen=True, slots=True)
class MonoIdentityHandler:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    timeout_seconds: float = 30.0

    def query(self, request: QueryRequest) -> QueryResult:
        secret = request.secrets.get(API_SECRET_KEY)
        if not isinstance(secret, str) or not secret:
            return QueryResult(QueryStatus.UNAUTHORIZED_PROVIDER_SESSION)
        number = request.payload.get("number")
        if not isinstance(number, str) or _NUMBER.fullmatch(number) is None:
            return QueryResult(QueryStatus.INVALID_QUERY)
        try:
            with httpx.Client(
                base_url=f"https://{API_HOST}",
                headers={"accept": "application/json", "mono-sec-key": secret},
                timeout=self.timeout_seconds,
                transport=self.transport,
                follow_redirects=False,
            ) as client:
                response = client.post("/v3/lookup/nin", json={"nin": number})
            body = response.json()
        except httpx.TimeoutException:
            return QueryResult(QueryStatus.TIMEOUT)
        except (httpx.HTTPError, ValueError):
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        if not isinstance(body, Mapping):
            return QueryResult(QueryStatus.MALFORMED_PROVIDER_RESPONSE)
        if response.status_code != 200:
            said = str(body.get("message", "")).casefold()
            if response.status_code == 400 and said.startswith("invalid nin"):
                return QueryResult(QueryStatus.NOT_FOUND)
            if response.status_code in (401, 403):
                return QueryResult(QueryStatus.UNAUTHORIZED_PROVIDER_SESSION)
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        known = body.get("data")
        matches = (
            _compare(request.payload, known) if isinstance(known, Mapping) else None
        )
        if matches is None:
            return QueryResult(QueryStatus.MALFORMED_PROVIDER_RESPONSE)
        return QueryResult(QueryStatus.SUCCEEDED, {"matches": matches})


@dataclass(frozen=True, slots=True)
class MonoIdentityConnector:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.REQUEST})
    check_capabilities: tuple[str, ...] = (IDENTITY_CHECK,)
    #: About a person: asked only as the consent setting allows.
    consent_capabilities: tuple[str, ...] = (IDENTITY_CHECK,)
    answer_fields: Mapping[str, frozenset[str]] = field(
        default_factory=lambda: {IDENTITY_CHECK: frozenset({"matches"})}
    )

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        return MonoIdentityHandler(self.transport)

    def validate_connection(
        self,
        *,
        config: dict[str, object],
        secrets: dict[str, object],
    ) -> tuple[Diagnostic, ...]:
        # Every lookup is paid and names a person, so none is made to test.
        if not secrets.get(API_SECRET_KEY):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


IDENTITY_PLUGIN: Final = MonoIdentityConnector()
