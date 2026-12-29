"""A port gone dark is one alarm, a weak device one, a lone dark device none."""

from __future__ import annotations

from dotmac_network_control.signals import judged

LIMITS = {"weak": -27, "percent": 50, "least": 3}


def test_a_dark_port_is_one_alarm_however_many_are_behind_it():
    held = [(f"SERIAL{n}", "offline", None) for n in range(8)]
    assert judged({("OLT one", "0/1/1"): held}, **LIMITS) == [
        "Customers without light on OLT one, port 0/1/1"
    ]


def test_a_weak_device_is_named_and_a_lone_dark_one_is_not():
    held = [
        ("SERIAL1", "online", -30.0),
        ("SERIAL2", "offline", None),
        ("SERIAL3", "online", -20.0),
        ("SERIAL4", "online", None),
    ]
    assert judged({("OLT one", "0/1/1"): held}, **LIMITS) == [
        "Weak signal at device SERIAL1"
    ]
