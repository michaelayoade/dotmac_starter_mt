"""An outage that names a port reaches its devices; a swap carries the Wi-Fi."""

from __future__ import annotations

from dotmac_network_observability import telling
from dotmac_pon_access import signals


def test_a_port_named_as_the_alarm_names_it(monkeypatch):
    ports = [("0/1/2", ["SERIAL0001"]), ("0/1/3", ["SERIAL0002"])]
    monkeypatch.setattr(signals.Signals, "ports", lambda self, db, tenant, ref: ports)
    assert signals.behind(None, None, "olt-1 0/1/2") == ["SERIAL0001"]
    assert signals.behind(None, None, "olt-1") == ["SERIAL0001", "SERIAL0002"]


def test_a_trouble_is_named_for_people():
    assert telling._named("troubles:network_control") == "Network trouble"
    assert telling._named("rule:1") == "rule:1"
