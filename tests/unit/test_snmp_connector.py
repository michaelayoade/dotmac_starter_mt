"""A device read over SNMP, with made-up answers. No library, no network."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from dotmac_connector_snmp import PLUGIN
from dotmac_connector_snmp.plugin import SnmpReads, read
from dotmac_connector_snmp.wire import Device
from dotmac_integration.conformance import assert_plugin_conforms
from dotmac_integration.spi import NetworkTargetError, QueryStatus, require_not_ours


@dataclass
class _Request:
    config: dict
    payload: dict
    secrets: dict


class _Session:
    def __init__(self) -> None:
        self.asked = 0

    def get(self, device, oids):
        self.asked += 1
        said = {"1.3.6.1.2.1.1.3.0": 500}
        for oid in oids:
            if ".31.1.1.1.6." in oid or ".31.1.1.1.10." in oid:
                said[oid] = 1000 * self.asked
            if ".2.2.1.8." in oid:
                said[oid] = 1
        return said

    def table(self, device, column):
        return {3: "ether1"}


def test_it_conforms() -> None:
    assert_plugin_conforms(PLUGIN)


def test_traffic_is_the_counts_themselves() -> None:
    device = Device("192.0.2.10", 161, 1.0, 0, community="made-up")
    said = read(_Session(), device, ["ether1", "gone"])
    assert said["uptime_seconds"] == 5
    assert said["interfaces"] == [
        {"name": "ether1", "up": True, "in_octets": 1000, "out_octets": 1000}
    ]


@pytest.mark.parametrize(
    "address", ["127.0.0.1", "::1", "169.254.169.254", "0.0.0.0", "192.0.2.10"]
)
def test_an_address_of_ours_is_refused_whatever_the_range_covers(address) -> None:
    def ours(found: str) -> None:
        if found == "192.0.2.10":  # stands for the database's address
            raise ValueError("ours")

    reads = SnmpReads(session=_Session(), refuse_ours=ours)
    everything = "::/0" if ":" in address else "0.0.0.0/0"
    config = {
        "port": 161,
        "_network_targets": [
            {"cidr": everything, "protocol": "udp", "first_port": 161, "last_port": 161}
        ],
    }
    result = reads.query(
        _Request(config, {"device_address": address}, {"snmp_community": "made-up"})
    )
    assert result.status is QueryStatus.INVALID_QUERY
    assert reads.session.asked == 0


def test_an_app_service_is_refused_after_its_name_is_looked_up() -> None:
    with pytest.raises(NetworkTargetError):
        require_not_ours(
            "192.0.2.20",
            held_here=lambda address: False,
            names=lambda: ("database.test",),
            resolve=lambda name, port, type: [(2, 1, 6, "", ("192.0.2.20", 0))],
        )


def test_this_computers_own_address_is_refused() -> None:
    with pytest.raises(NetworkTargetError):
        require_not_ours("192.0.2.30", held_here=lambda address: True)


@pytest.mark.parametrize(
    "secrets, config, allowed",
    [
        ({}, {}, False),
        ({"snmp_auth_password": "made-up"}, {}, False),
        ({"snmp_auth_password": "made-up"}, {"without_secrecy": True}, True),
        ({"snmp_auth_password": "made-up", "snmp_priv_password": "x"}, {}, True),
    ],
)
def test_a_v3_user_is_never_asked_unprotected_unnoticed(
    secrets, config, allowed
) -> None:
    found = PLUGIN.validate_connection(
        config={"username": "reader", **config}, secrets=secrets
    )
    assert (not found) is allowed


def test_switching_on_asks_it_one_thing_over_udp() -> None:
    from dotmac_integration.connections import range_targets

    assert PLUGIN.test_question == ("device.snmp.read.v1", {})
    (target,), wrong = range_targets(PLUGIN, {"port": 161}, "192.0.2.0/24")
    assert target.protocol == "udp" and wrong is None
