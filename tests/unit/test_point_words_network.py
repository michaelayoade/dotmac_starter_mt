"""The network points say each call their owner makes."""

from __future__ import annotations

import inspect

import pytest
from dotmac_kernel.contributions import Partner

from app.example.assembly import assembly

CALLS = {
    "ipam.holders": "choices customer names",
    "network_access.customer_numbers": "target",
    "network_control.found_devices": "found",
    "network_control.holder_name": "target",
    "network_control.login_secret": "target",
    "network_inventory.device_address": "ranges give",
    "network_inventory.device_manage": "manage",
    "network_inventory.device_watch": "watch",
    "network_inventory.port_use": "ask",
    "network_observability.paths": "above",
    "network_observability.reader": "read",
    "network_observability.series": "since states",
    "network_observability.troubles": "rising",
    "network_topology.feeds": "proposals",
    "pon_access.device_stock": "take_back",
    "pon_access.fibre_ends": "choices end_of named",
    "pon_access.hand_over": "release receive correct hand_to custody holder",
    "pon_access.may_hand_out": "ask",
    "pon_access.visits": "serials visit_of",
    "remote_access.carrier": "running wish confirmed why_not_shut sends_through",
}

#: A method of a shared object that another point's owner calls, not this one.
ELSEWHERE = {
    "pon_access.hand_over": {"carry", "restart", "look", "cleared"},
}


def _points() -> dict:
    return {p.name: p for m in assembly.modules for p in m.extension_points}


@pytest.mark.parametrize("name", sorted(CALLS))
def test_the_point_says_its_calls(name: str) -> None:
    asks = _points()[name].asks
    assert asks is not None
    assert sorted(a.attr for a in asks) == sorted(CALLS[name].split())


@pytest.mark.parametrize("name", sorted(CALLS))
def test_no_giver_has_a_method_nobody_named(name: str) -> None:
    named = set(CALLS[name].split()) | ELSEWHERE.get(name, set())
    for manifest in assembly.modules:
        for given in manifest.contributions:
            if given.point != name or not isinstance(given.entry, Partner):
                continue
            target = given.entry.target
            if inspect.isroutine(target):
                assert named == {"target"}
                continue
            methods = {
                attr
                for attr, value in inspect.getmembers(type(target), inspect.isroutine)
                if not attr.startswith("_")
            }
            assert methods <= named, (given.entry.code, methods - named)


def test_missed_address_changes_are_taken_up_by_the_run() -> None:
    found = {
        h.name: h.after_absence
        for m in assembly.modules
        for h in getattr(m, "event_handlers", ())
        if h.name.startswith("services.addresses.")
    }
    assert len(found) == 4
    assert set(found.values()) == {"run_services"}


#: Not said while ``absent`` is unsaid: each asker reads "nobody there" as an
#: answer.
UNSAID = """
network_access.login_changed
network_assurance.alarms
network_control.charging_on
network_control.decide_again
network_control.running_sessions
network_control.service_account
network_control.signals
qualification.masts
pon_access.device_actions
""".split()


@pytest.mark.parametrize("name", UNSAID)
def test_nobody_there_is_not_yet_answered_for(name: str) -> None:
    point = _points()[name]
    assert point.absent is None and point.asks is None
