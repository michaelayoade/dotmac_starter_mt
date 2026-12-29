"""Looking an address up: the supplier's answer, and nothing without the switch.
Written new, not run."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from dotmac_connector_map_tiles.geocode import GEOCODE, MANIFEST, GeocodeClient
from dotmac_customers import place_changes, point_lookup_link
from dotmac_customers.capability_contracts import CONTRACTS
from dotmac_customers.lookup_words import NOT_ADDRESS
from dotmac_kernel.lists import ActionRefused


def _client(supplier: str, status: int, body: object) -> GeocodeClient:
    transport = httpx.MockTransport(lambda request: httpx.Response(status, json=body))
    return GeocodeClient(supplier, "ng", "key", transport)


@pytest.mark.parametrize(
    ("supplier", "feature"),
    [
        ("maptiler", {"center": [7.5, 9.25], "place_name": "A street"}),
        (
            "mapbox",
            {
                "geometry": {"coordinates": [7.5, 9.25]},
                "properties": {"full_address": "A street"},
            },
        ),
    ],
)
def test_the_answer_is_a_point(supplier: str, feature: dict[str, object]) -> None:
    found = _client(supplier, 200, {"features": [feature]}).find("A street")
    assert found is not None
    assert (found.latitude, found.longitude) == (
        Decimal("9.250000"),
        Decimal("7.500000"),
    )
    assert _client(supplier, 200, {"features": []}).find("A street") is None


@pytest.mark.parametrize("body", [{}, {"features": [{"center": [999, 999]}]}])
def test_a_wrong_answer_is_no_answer(body: object) -> None:
    with pytest.raises(ConnectionError):
        _client("maptiler", 200, body).find("A street")
    with pytest.raises(ConnectionError):
        _client("maptiler", 403, {"features": []}).find("A street")


def test_off_until_set_up(monkeypatch: pytest.MonkeyPatch) -> None:
    assert point_lookup_link.ON.default is False
    assert GEOCODE in CONTRACTS and MANIFEST.capabilities[0].capability_id == GEOCODE
    monkeypatch.setattr(point_lookup_link, "link_on", lambda *args: False)
    finder = point_lookup_link._Finder()
    assert not finder.ready(None, uuid4())  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("typed", "sent"),
    [
        ("12-14 Market Road", "12-14 Market Road"),
        ("Call 0800 000 0000 Market Road", "Call Market Road"),
        ("a@example.com Market Road", "Market Road"),
    ],
)
def test_no_phone_or_mail_address_goes_out(typed: str, sent: str) -> None:
    assert " ".join(NOT_ADDRESS.sub("", typed).split()) == sent


@pytest.mark.parametrize(
    ("supplier", "feature", "exact"),
    [
        ("maptiler", {"place_type": ["address"], "address": "12"}, True),
        ("maptiler", {"place_type": ["address"]}, False),
        ("maptiler", {"place_type": ["municipality"]}, False),
        ("mapbox", {"accuracy": "rooftop", "type": "address"}, True),
        ("mapbox", {"accuracy": "interpolated", "type": "address"}, False),
        ("mapbox", {"accuracy": "rooftop", "type": "street"}, False),
    ],
)
def test_only_the_house_itself_is_exact(
    supplier: str, feature: dict[str, object], exact: bool
) -> None:
    if supplier == "mapbox":
        found = {
            "geometry": {"coordinates": [7.5, 9.25]},
            "properties": {
                "feature_type": feature["type"],
                "coordinates": {"accuracy": feature["accuracy"]},
            },
        }
    else:
        found = {"center": [7.5, 9.25], **feature}
    point = _client(supplier, 200, {"features": [found]}).find("A street")
    assert point is not None and point.exact is exact


def test_our_technician_only_says_what_is_wrong() -> None:
    from dotmac_kernel.doctype import OWN_ACTIONS, OWN_KINDS

    assert OWN_KINDS["customers.place_change"] == "holder_party_id"
    assert OWN_ACTIONS["customers.place_change"] == {"propose"}


def test_a_rough_point_is_not_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    rough = SimpleNamespace(rough=True)
    monkeypatch.setattr(place_changes, "_deciding", lambda ctx, record_id: rough)
    with pytest.raises(ActionRefused):
        place_changes._accept(None, uuid4(), key=None)  # type: ignore[arg-type]
