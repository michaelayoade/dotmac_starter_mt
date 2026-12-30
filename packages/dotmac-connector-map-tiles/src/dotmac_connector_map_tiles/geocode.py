"""A written address turned into a point, by one of a fixed list of suppliers.

No host is ever typed. The key is a server's and is sealed; only the words of
an address are sent.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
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
    SecretBindingDeclaration,
    SpiRange,
)

CONNECTOR_KEY: Final = "map_geocode"
GEOCODE: Final = "map.geocode.v1"
#: The published contract this connector claims to implement (ADR-0024 10).
GEOCODE_CONTRACT: Final = (
    "a7b4d6f55f6506ea66178bfcb411a3c0ebd9b8f8210383f76333e08e1dd9a62f"
)
KEY: Final = "server_key"
#: A person is waiting.
TIMEOUT: Final = 10.0
_HOSTS: Final = {"mapbox": "api.mapbox.com", "maptiler": "api.maptiler.com"}
#: Mapbox's words for a point that is the house's own, not one worked out.
_AT_HOUSE: Final = ("rooftop", "parcel", "point")
_SIX: Final = Decimal("0.000001")

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.6,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=GEOCODE,
            config_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["supplier"],
                "properties": {
                    "supplier": {"type": "string", "enum": sorted(_HOSTS)},
                    # two letters: answers from this country only
                    "country": {"type": "string", "pattern": r"^([a-z]{2})?$"},
                },
            },
            modes=frozenset({ConnectorMode.REQUEST}),
            claims_contract_digest=GEOCODE_CONTRACT,
        ),
    ),
    secret_bindings=(SecretBindingDeclaration(name=KEY, description="Server key."),),
    egress=EgressDeclaration(hosts=tuple(sorted(_HOSTS.values()))),
)


@dataclass(frozen=True, slots=True)
class Point:
    latitude: Decimal
    longitude: Decimal
    #: What the supplier says it found, for the person who decides.
    label: str
    #: The house itself. A street, a town or anything unsure is not.
    exact: bool = False


def _point(supplier: str, body: Any) -> Point | None:
    features = body["features"]
    if not features:
        return None
    first = features[0]
    if supplier == "mapbox":
        longitude, latitude = first["geometry"]["coordinates"]
        properties = first["properties"]
        label = properties.get("full_address") or ""
        accuracy = (properties.get("coordinates") or {}).get("accuracy")
        exact = properties.get("feature_type") == "address" and accuracy in _AT_HOUSE
    else:
        longitude, latitude = first["center"]
        label = first.get("place_name") or ""
        # a street comes back as an "address" too, without a house number
        exact = "address" in (first.get("place_type") or ()) and bool(
            first.get("address")
        )
    found = Point(
        Decimal(str(latitude)).quantize(_SIX),
        Decimal(str(longitude)).quantize(_SIX),
        str(label)[:200],
        bool(exact),
    )
    if not (-90 <= found.latitude <= 90 and -180 <= found.longitude <= 180):
        raise ValueError("not a point on the map")
    return found


@dataclass(frozen=True, slots=True)
class GeocodeClient:
    supplier: str
    country: str = ""
    key: str = field(default="", repr=False)
    transport: httpx.BaseTransport | None = field(default=None, repr=False)

    def find(self, words: str) -> Point | None:
        """The best match, or ``None``. ``ConnectionError`` where the supplier
        did not answer as it should; the message never holds the address."""
        base = f"https://{_HOSTS[self.supplier]}"
        given = {"limit": "1"}
        if self.country:
            given["country"] = self.country
        if self.supplier == "mapbox":
            url = f"{base}/search/geocode/v6/forward"
            # permanent: what is found is kept
            given |= {"q": words, "permanent": "true", "access_token": self.key}
        else:
            url = f"{base}/geocoding/{quote(words, safe='')}.json"
            given["key"] = self.key
        try:
            with httpx.Client(
                timeout=TIMEOUT, transport=self.transport, follow_redirects=False
            ) as http:
                response = http.get(url, params=given)
            if response.status_code != 200:
                raise ConnectionError("the map supplier refused")
            return _point(self.supplier, response.json())
        except (
            httpx.HTTPError,
            KeyError,
            IndexError,
            TypeError,
            ValueError,
            InvalidOperation,
        ):
            raise ConnectionError("the map supplier did not answer") from None


@dataclass(frozen=True, slots=True)
class _Test:
    """Asks where one town is: nothing of anybody's."""

    transport: httpx.BaseTransport | None = field(default=None, repr=False)

    def query(self, request: QueryRequest) -> QueryResult:
        try:
            client = GeocodeClient(
                str(request.config["supplier"]),
                str(request.config.get("country") or ""),
                request.secrets[KEY],
                self.transport,
            )
            client.find("Abuja")
        except (KeyError, ConnectionError):
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        return QueryResult(QueryStatus.SUCCEEDED, {"host": _HOSTS[client.supplier]})


@dataclass(frozen=True, slots=True)
class GeocodeConnector:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.REQUEST})
    live_capabilities: tuple[str, ...] = (GEOCODE,)
    live_secrets: tuple[str, ...] = (KEY,)
    test_question: tuple[str, Mapping[str, object]] = (GEOCODE, {})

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
        return GeocodeClient(
            str(config["supplier"]),
            str(config.get("country") or ""),
            secrets[KEY],
            self.transport,
        )

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        if str(config.get("supplier")) not in _HOSTS or not secrets.get(KEY):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


PLUGIN: Final = GeocodeConnector()
