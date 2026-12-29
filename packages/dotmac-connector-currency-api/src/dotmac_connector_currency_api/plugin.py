"""Daily exchange rates from the community data set currency-api.

The hosts are fixed. Only a currency code is sent; nothing secret is held."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Final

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
    SpiRange,
)

CONNECTOR_KEY: Final = "currency_api"
RATES: Final = "fx.rates.daily.v1"
#: The published contract this connector claims to implement (ADR-0024 10).
RATES_CONTRACT: Final = (
    "7274b5ffae0e472362c649a986712d9afb266fd095bbed4749c98302865f3d8c"
)
#: The second is asked when the first does not answer.
HOSTS: Final = (
    ("latest.currency-api.pages.dev", "/v1/currencies/{code}.json"),
    (
        "cdn.jsdelivr.net",
        "/npm/@fawazahmed0/currency-api@latest/v1/currencies/{code}.json",
    ),
)
TIMEOUT: Final = 10.0
_MOST_BYTES: Final = 1_000_000
_CODE: Final = re.compile(r"[A-Z]{3}")

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.6,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=RATES,
            config_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {},
            },
            modes=frozenset({ConnectorMode.REQUEST}),
            claims_contract_digest=RATES_CONTRACT,
        ),
    ),
    secret_bindings=(),
    egress=EgressDeclaration(hosts=tuple(sorted(host for host, _ in HOSTS))),
)


def _read(content: bytes, code: str) -> tuple[date, dict[str, Decimal]] | None:
    """None for anything but the published shape. Rates are read as written,
    never through a float; codes that are not three letters are dropped."""
    try:
        said = json.loads(content, parse_float=Decimal, parse_int=Decimal)
        day = date.fromisoformat(said["date"])
        held = said[code.lower()]
        rates = {
            key.upper(): value
            for key, value in held.items()
            if isinstance(value, Decimal) and value.is_finite() and value > 0
        }
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    rates = {key: value for key, value in rates.items() if _CODE.fullmatch(key)}
    return (day, rates) if rates else None


@dataclass(frozen=True, slots=True)
class RatesClient:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)

    def rates(self, base: str) -> tuple[date, Mapping[str, Decimal]] | None:
        """The day and how much of each currency one ``base`` is; None where
        neither host gives a usable answer."""
        code = base.upper()
        if _CODE.fullmatch(code) is None:
            return None
        for host, path in HOSTS:
            url = f"https://{host}{path.format(code=code.lower())}"
            try:
                with httpx.Client(
                    timeout=TIMEOUT, transport=self.transport, follow_redirects=False
                ) as http:
                    response = http.get(url)
            except httpx.HTTPError:
                continue
            if response.status_code != 200 or len(response.content) > _MOST_BYTES:
                continue
            found = _read(response.content, code)
            if found is not None:
                return found
        return None


@dataclass(frozen=True, slots=True)
class _Test:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)

    def query(self, request: QueryRequest) -> QueryResult:
        found = RatesClient(self.transport).rates("USD")
        if found is None:
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        day, rates = found
        return QueryResult(
            QueryStatus.SUCCEEDED,
            {"date": day.isoformat(), "currencies": len(rates)},
        )


@dataclass(frozen=True, slots=True)
class CurrencyApiConnector:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.REQUEST})
    live_capabilities: tuple[str, ...] = (RATES,)
    live_secrets: tuple[str, ...] = ()
    test_question: tuple[str, Mapping[str, object]] = (RATES, {})

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        return _Test(self.transport)

    def live_client(
        self,
        capability_id: str,
        *,
        config: Mapping[str, object],
        secrets: Mapping[str, str],
    ) -> Any:
        self.manifest.require_declares(capability_id)
        return RatesClient(self.transport)

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        return ()


PLUGIN: Final = CurrencyApiConnector()
