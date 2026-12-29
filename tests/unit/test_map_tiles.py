"""Map tiles: fixed hosts, fetched by the browser, nothing passed through."""

from __future__ import annotations

import pytest
from dotmac_connector_map_tiles.plugin import TILES, MapTilesConnector

CONFIG = {
    "supplier": "maptiler",
    "style": "streets",
    "credit": "Example",
    "site": "https://app.example",
    "browser_key": "restricted-key",
}


def client(**changed):
    config = {**CONFIG, **changed}
    return MapTilesConnector().live_client(TILES, config=config, secrets={})


@pytest.mark.parametrize(
    "supplier,host",
    [
        ("maptiler", "api.maptiler.com"),
        ("mapbox", "api.mapbox.com"),
        ("stadia", "tiles.stadiamaps.com"),
    ],
)
def test_the_browser_is_sent_to_the_suppliers_own_host(supplier, host):
    made = client(supplier=supplier)
    assert made.host == host
    assert made.browser_url.startswith(f"https://{host}/")


def test_stadia_is_given_no_key():
    assert "restricted-key" not in client(supplier="stadia").browser_url


def test_a_supplier_that_needs_a_key_is_not_connected_without_one():
    connector = MapTilesConnector()
    without = {**CONFIG, "browser_key": ""}
    assert connector.validate_connection(config=without, secrets={})
    assert not connector.validate_connection(
        config={**without, "supplier": "stadia"}, secrets={}
    )


def test_the_connector_holds_no_secret():
    assert MapTilesConnector().manifest.secret_bindings == ()
