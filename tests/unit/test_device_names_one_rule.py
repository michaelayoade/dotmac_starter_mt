"""A device is named one way by the network link, whatever the capitals."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_network_control import desired
from dotmac_services import network_link


def test_a_router_is_looked_up_as_its_record_spells_it(monkeypatch) -> None:
    monkeypatch.setattr(
        desired, "access_of", lambda db, tenant, ref: SimpleNamespace(device_ref="Ab1")
    )
    assert network_link._as_recorded(None, uuid4(), "AB1") == "Ab1"


def test_two_records_and_no_exact_spelling_are_never_guessed(monkeypatch) -> None:
    def several(db, tenant, ref):
        raise desired.DeviceError(desired.AMBIGUOUS)

    monkeypatch.setattr(desired, "access_of", several)
    assert network_link._as_recorded(None, uuid4(), "AB1") == "AB1"


def test_a_stop_for_a_device_two_services_name_is_held(monkeypatch) -> None:
    service = SimpleNamespace(status="active")
    monkeypatch.setattr(network_link, "_switches", lambda db, tenant, values: True)
    monkeypatch.setattr(network_link, "_device_is_anothers", lambda *a: True)
    db = SimpleNamespace(scalar=lambda query: service)
    said = network_link._still_wanted(db, uuid4(), "ab1", "configuration", "", {})
    assert said.startswith("not sent: ")
