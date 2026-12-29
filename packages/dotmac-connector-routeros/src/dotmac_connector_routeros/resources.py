"""What may be read and written, as data: menu, fields, and how to compare them.

The router rewrites what it is given (``10M`` becomes ``10000000``, a host loses
its ``/32``), so a value is compared in its canonical form. A field that the
router changes by itself (a countdown) is never compared.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final

SECRET_MARKERS: Final = (
    "password",
    "secret",
    "private-key",
    "preshared-key",
    "pre-shared-key",
    "passphrase",
    "token",
    "auth-key",
    "authentication-key",
    "md5-key",
)


def is_secret_field(name: str) -> bool:
    return any(marker in name.lower() for marker in SECRET_MARKERS)


@dataclass(frozen=True, slots=True)
class Resource:
    path: str
    fields: frozenset[str]
    required: frozenset[str]
    secrets: frozenset[str] = frozenset()  # given by reference, never shown


def _resource(
    path: str, required: str, optional: str = "", secrets: str = ""
) -> Resource:
    need = frozenset(required.split())
    hidden = frozenset(secrets.split())
    return Resource(path, need | frozenset(optional.split()) | hidden, need, hidden)


_FILTER = (
    "src-address dst-address src-address-list dst-address-list protocol src-port "
    "dst-port in-interface out-interface in-interface-list out-interface-list "
)
_ROUTE = (
    "gateway distance routing-table scope target-scope check-gateway blackhole "
    "unreachable prohibit disabled"
)

RESOURCES: Final[Mapping[str, Resource]] = {
    "firewall_address_list": _resource(
        "/ip/firewall/address-list", "list address", "timeout disabled"
    ),
    "firewall_filter": _resource(
        "/ip/firewall/filter",
        "chain action",
        _FILTER
        + "connection-state connection-nat-state jump-target log log-prefix disabled",
    ),
    "firewall_nat": _resource(
        "/ip/firewall/nat",
        "chain action",
        _FILTER + "to-addresses to-ports ipsec-policy disabled",
    ),
    "simple_queue": _resource(
        "/queue/simple",
        "name target",
        "max-limit limit-at burst-limit burst-threshold burst-time priority queue "
        "parent disabled",
    ),
    "ipv4_address": _resource("/ip/address", "address interface", "network disabled"),
    "ipv6_address": _resource(
        "/ipv6/address", "address interface", "advertise eui-64 no-dad disabled"
    ),
    "ipv4_route": _resource("/ip/route", "dst-address", _ROUTE),
    "ipv6_route": _resource("/ipv6/route", "dst-address", _ROUTE),
    "bgp_connection": _resource(
        "/routing/bgp/connection",
        "name remote.address remote.as local.role",
        # Our AS: `as` before RouterOS 7.20, an `instance` from 7.20 on.
        "instance as remote.port local.address routing-table templates "
        "input.filter output.filter-chain disabled",
    ),
    "ospf_instance": _resource(
        "/routing/ospf/instance",
        "name version router-id",
        "routing-table vrf disabled",
    ),
    "ospf_area": _resource(
        "/routing/ospf/area",
        "name instance area-id",
        "type default-cost disabled",
    ),
    "ospf_interface_template": _resource(
        "/routing/ospf/interface-template",
        "area",
        "interfaces networks type cost priority hello-interval dead-interval "
        "retransmit-interval transmit-delay passive disabled",
    ),
    "routing_filter_rule": _resource("/routing/filter/rule", "chain rule", "disabled"),
    "vlan_interface": _resource(
        "/interface/vlan", "name vlan-id interface", "mtu disabled"
    ),
    "pppoe_server": _resource(
        "/interface/pppoe-server/server",
        "service-name interface",
        "default-profile max-mtu max-mru authentication one-session-per-host "
        "disabled",
    ),
    "wireguard_peer": _resource(
        "/interface/wireguard/peers",
        "interface public-key allowed-address",
        "name endpoint-address endpoint-port persistent-keepalive disabled",
        "preshared-key",
    ),
}

#: The first RouterOS 7 release whose BGP connections belong to an instance.
BGP_INSTANCE_SINCE: Final = (7, 20)

_NOT_COMPARED: Final = frozenset({"timeout"})
_RATE: Final = re.compile(r"^(\d+(?:\.\d+)?)([kMG]?)$")
_SCALE: Final = {"": 1, "k": 1_000, "M": 1_000_000, "G": 1_000_000_000}


def _host(value: str) -> str:
    """An address match: a single host is written without its full prefix."""
    negated = value[:1] == "!"
    body = value[1:] if negated else value
    try:
        network = ipaddress.ip_network(body, strict=False)
    except ValueError:
        return value
    text = str(network)
    if network.prefixlen == network.max_prefixlen:
        text = str(network.network_address)
    return ("!" if negated else "") + text


def _interface(value: str) -> str:
    """An address with its prefix, always written with the prefix."""
    try:
        return str(ipaddress.ip_interface(value))
    except ValueError:
        return value


def _network_list(value: str) -> str:
    return ",".join(_interface(part) for part in value.split(","))


def _rate(value: str) -> str:
    out = []
    for part in value.split("/"):
        match = _RATE.match(part)
        if match is None:
            return value
        out.append(str(int(float(match.group(1)) * _SCALE[match.group(2)])))
    return "/".join(out)


_CANON: Final[Mapping[tuple[str, str], Callable[[str], str]]] = {
    ("firewall_address_list", "address"): _host,
    ("firewall_filter", "src-address"): _host,
    ("firewall_filter", "dst-address"): _host,
    ("firewall_nat", "src-address"): _host,
    ("firewall_nat", "dst-address"): _host,
    ("simple_queue", "target"): _network_list,
    ("simple_queue", "max-limit"): _rate,
    ("simple_queue", "limit-at"): _rate,
    ("simple_queue", "burst-limit"): _rate,
    ("simple_queue", "burst-threshold"): _rate,
    ("ipv4_address", "address"): _interface,
    ("ipv6_address", "address"): _interface,
    ("ipv4_route", "dst-address"): _interface,
    ("ipv6_route", "dst-address"): _interface,
    ("wireguard_peer", "allowed-address"): _network_list,
}


def text_of(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def canonical(resource: str, field: str, value: str) -> str:
    convert = _CANON.get((resource, field))
    return value if convert is None else convert(value)


def differing(
    resource: str, row: Mapping[str, str], wished: Mapping[str, str]
) -> list[str]:
    """The wished fields a row does not show. A countdown is not comparable. A
    secret is compared here and leaves the connector only as a field name."""
    out = []
    for field, value in sorted(wished.items()):
        if field in _NOT_COMPARED:
            continue
        seen = row.get(field)
        if seen is None and value == "false":
            continue  # the router omits some false flags
        if seen is None or canonical(resource, field, seen) != canonical(
            resource, field, value
        ):
            out.append(field)
    return out


__all__ = [
    "BGP_INSTANCE_SINCE",
    "RESOURCES",
    "SECRET_MARKERS",
    "Resource",
    "canonical",
    "differing",
    "is_secret_field",
    "text_of",
]
