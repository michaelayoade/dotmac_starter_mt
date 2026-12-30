"""A shared connection reaches only devices the network records list."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_integration import device_list


@pytest.fixture(autouse=True)
def lister(monkeypatch):
    monkeypatch.setattr(device_list, "_LISTER", [])


def test_without_a_list_no_address_is_reached():
    with pytest.raises(device_list.NotListed):
        device_list.require_listed(
            None, uuid4(), "edge", {"device_address": "192.0.2.10"}
        )


def test_only_a_listed_address_is_reached():
    device_list.install_device_list(lambda db, t, name: frozenset({"192.0.2.10"}))
    device_list.require_listed(
        None, uuid4(), "edge", {"device_address": "192.0.2.10"}
    )
    with pytest.raises(device_list.NotListed):
        device_list.require_listed(
            None, uuid4(), "edge", {"device_address": "192.0.2.11"}
        )


def test_a_connection_with_its_own_address_takes_no_other():
    from dotmac_connector_routeros.connection import with_device
    from dotmac_connector_routeros.errors import NotSent

    body = {"device_address": "192.0.2.10", "resource": "x"}
    config, rest = with_device({}, body)
    assert config["address"] == "192.0.2.10"
    assert rest == {"resource": "x"}
    with pytest.raises(NotSent):
        with_device({"address": "192.0.2.1"}, body)
