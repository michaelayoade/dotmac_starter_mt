"""A router that does not answer is read as down, and asked nothing more."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

from dotmac_network_control.readings import Readings


def test_no_answer_is_down_and_one_question() -> None:
    asked: list[str] = []

    class Silent:
        def read(self, open_session, tenant, connection, capability, payload):
            asked.append(capability)
            raise LookupError("provider_unavailable")

    access = SimpleNamespace(
        connection="made-up", address="192.0.2.1", device_type="routeros"
    )
    db = SimpleNamespace(scalar=lambda query: access)

    found = Readings(lambda: Silent()).read(
        lambda: nullcontext(db), uuid4(), "router-1", ("ether1",)
    )

    assert found == {"reachable": (0, "yes_no")}
    assert asked == ["router.system.read.v1"]


def test_a_refusal_is_no_reading_not_an_outage() -> None:
    class Refusing:
        def read(self, open_session, tenant, connection, capability, payload):
            raise LookupError("unauthorized_provider_session")

    access = SimpleNamespace(
        connection="made-up", address="192.0.2.1", device_type="snmp"
    )
    db = SimpleNamespace(scalar=lambda query: access)

    found = Readings(lambda: Refusing()).read(
        lambda: nullcontext(db), uuid4(), "switch-1", ()
    )

    assert found is None
