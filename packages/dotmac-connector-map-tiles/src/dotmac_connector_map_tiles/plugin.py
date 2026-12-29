"""Map background tiles from one of a fixed list of suppliers.

No host is ever typed: the supplier is chosen from the list, so what a page may
load is known. The browser asks the supplier itself, because the suppliers do
not let tiles be passed through another server or stored (see README). Nothing
secret is held: the key that reaches the browser is one the supplier restricts
to this application's address, or there is none.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final
from urllib.parse import quote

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

CONNECTOR_KEY: Final = "map_tiles"
TILES: Final = "map.tiles.v1"
#: The published contract this connector claims to implement (ADR-0024 10).
TILES_CONTRACT: Final = (
    "8a2df66627f9392f99e98957ccac515d6c120f935ea3ae7d4408d273fa7b34e5"
)
#: A person is waiting.
TIMEOUT: Final = 10.0
_PICTURES: Final = ("image/png", "image/jpeg", "image/webp")


@dataclass(frozen=True, slots=True)
class Supplier:
    host: str
    path: str
    #: The query name of the key; empty: the supplier knows the site by the
    #: address the browser says it comes from, and no key is sent.
    key_name: str


SUPPLIERS: Final[Mapping[str, Supplier]] = {
    "maptiler": Supplier(
        "api.maptiler.com", "/maps/{style}/256/{z}/{x}/{y}.png", "key"
    ),
    "mapbox": Supplier(
        "api.mapbox.com",
        "/styles/v1/{style}/tiles/256/{z}/{x}/{y}",
        "access_token",
    ),
    "stadia": Supplier("tiles.stadiamaps.com", "/tiles/{style}/{z}/{x}/{y}.png", ""),
}

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.6,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=TILES,
            config_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["supplier", "style", "credit", "site"],
                "properties": {
                    "supplier": {"type": "string", "enum": sorted(SUPPLIERS)},
                    "style": {
                        "type": "string",
                        "pattern": r"^[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)?$",
                        "maxLength": 100,
                    },
                    "credit": {"type": "string", "minLength": 1, "maxLength": 200},
                    "browser_key": {"type": "string", "maxLength": 300},
                    "site": {
                        "type": "string",
                        "pattern": r"^https://[^\s/?#@]{1,250}$",
                    },
                },
            },
            modes=frozenset({ConnectorMode.REQUEST}),
            claims_contract_digest=TILES_CONTRACT,
        ),
    ),
    secret_bindings=(),
    egress=EgressDeclaration(
        hosts=tuple(sorted(item.host for item in SUPPLIERS.values()))
    ),
)


@dataclass(frozen=True, slots=True)
class TileClient:
    host: str
    credit: str
    #: With ``{z}``, ``{x}``, ``{y}``, for the browser.
    browser_url: str


def _client(config: Mapping[str, object]) -> TileClient:
    supplier = SUPPLIERS[str(config["supplier"])]
    path = supplier.path.replace("{style}", str(config["style"]))
    url = f"https://{supplier.host}{path}"
    if supplier.key_name:
        key = str(config.get("browser_key") or "")
        if not key:
            raise KeyError("browser_key")
        url += f"?{supplier.key_name}={quote(key, safe='')}"
    return TileClient(supplier.host, str(config["credit"]), url)


@dataclass(frozen=True, slots=True)
class _Test:
    """Asks for the one tile of the whole world as a browser on this site
    would: with the site as where it comes from."""

    transport: httpx.BaseTransport | None = field(default=None, repr=False)

    def query(self, request: QueryRequest) -> QueryResult:
        try:
            client = _client(request.config)
            site = str(request.config["site"])
        except KeyError:
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        url = client.browser_url.format(z=0, x=0, y=0)
        try:
            with httpx.Client(
                timeout=TIMEOUT, transport=self.transport, follow_redirects=False
            ) as http:
                response = http.get(
                    url, headers={"Origin": site, "Referer": f"{site}/"}
                )
        except httpx.HTTPError:
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        kind = response.headers.get("content-type", "").split(";")[0]
        if response.status_code != 200 or kind not in _PICTURES:
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        return QueryResult(QueryStatus.SUCCEEDED, {"host": client.host})


@dataclass(frozen=True, slots=True)
class MapTilesConnector:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.REQUEST})
    live_capabilities: tuple[str, ...] = (TILES,)
    live_secrets: tuple[str, ...] = ()
    test_question: tuple[str, Mapping[str, object]] = (TILES, {})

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
        return _client(config)

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        supplier = SUPPLIERS.get(str(config.get("supplier")))
        if supplier is None or (supplier.key_name and not config.get("browser_key")):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


PLUGIN: Final = MapTilesConnector()
