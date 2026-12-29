"""A watched device's page shows that device's history and no other's."""

from __future__ import annotations

from dotmac_network_observability.definitions import RELATIONS


def test_the_device_page_has_its_three_histories():
    shown = {r.key: r for r in RELATIONS if r.of == "watched_device"}
    assert set(shown) == {"up_down", "readings", "trend"}
    assert {r.filter for r in shown.values()} == {"of_device"}
