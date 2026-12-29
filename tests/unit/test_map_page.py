"""The map page's declaration and what it lets a map draw."""

from __future__ import annotations

import pytest
from dotmac_kernel.page_types import MapLayer, MapPage, PageSpecError
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_staff_workspace.map_pages import _background

_WORD = LocalizedText("example.map", "Map")


def _page(*keys):
    return MapPage(
        code="example.map",
        title=_WORD,
        address="/example/map",
        read="example.read",
        layers=tuple(MapLayer(key, _WORD, "example.site") for key in keys),
    )


def test_a_map_has_layers_each_with_its_own_key():
    assert _page("a", "b").kind == "map"
    for keys in ((), ("a", "a")):
        with pytest.raises(PageSpecError):
            _page(*keys)


@pytest.mark.parametrize(
    "address",
    ["", "https://tiles.example/{z}/{x}/{y}.png", "//tiles.example/{z}/{x}/{y}"],
)
def test_no_outside_tile_address_is_drawn(address):
    assert _background({"background_address": address})["kind"] == "none"
