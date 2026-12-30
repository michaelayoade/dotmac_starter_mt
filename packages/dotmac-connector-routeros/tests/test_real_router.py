"""The connector against a real RouterOS CHR, on both transports.

Started by ``chr/run.sh``, which sets ``CHR_BASE_PORT``; skipped without it.
The router starts empty; this module gives it a password, a self-signed
certificate and TLS services. The configured address is from the documentation
range and is carried to the router under test.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import ssl
import time
import urllib.request
from dataclasses import replace
from functools import partial

import paramiko
import pytest
from dotmac_connector_routeros import RouterOsPlugin
from dotmac_connector_routeros.connection import connect
from dotmac_connector_routeros.export import export_config
from dotmac_integration.spi import ProvisionResultStatus as S
from dotmac_integration.spi import QueryStatus
from ros_support import PASSWORD, apply, config, observe, read

BASE = int(os.environ.get("CHR_BASE_PORT", "0"))
pytestmark = pytest.mark.skipif(not BASE, reason="run chr/run.sh")
PORTS = {8728: BASE + 728, 8729: BASE + 729, 80: BASE + 80, 443: BASE + 443}
SSH_PORT = BASE + 22


def rest(method: str, path: str, body: object = None, password: str = PASSWORD):
    token = base64.b64encode(f"admin:{password}".encode()).decode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{PORTS[80]}/rest{path}",
        data=None if body is None else json.dumps(body).encode(),
        method=method,
        headers={"Authorization": f"Basic {token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=60) as answer:  # noqa: S310
        data = answer.read()
    return json.loads(data) if data else None


def _ready() -> None:
    deadline = time.monotonic() + 600
    while True:
        for password in ("", PASSWORD):
            try:
                rest("GET", "/system/identity", password=password)
                return
            except OSError:
                time.sleep(3)
        assert time.monotonic() < deadline, "the router did not start"


@pytest.fixture(scope="module")
def router() -> dict[str, str]:
    """Set up once; returns the fingerprint, certificate and SSH host key."""
    _ready()
    try:
        rest(
            "POST",
            "/user/set",
            {"numbers": "admin", "password": PASSWORD},
            password="",
        )
    except OSError:
        pass  # RouterOS closes the session that changed its own password
    rest("GET", "/system/identity")
    if not any(c.get("name") == "srv" for c in rest("GET", "/certificate")):
        usage = "key-cert-sign,digital-signature,key-encipherment,tls-server"
        rest(
            "PUT",
            "/certificate",
            {
                "name": "srv",
                "common-name": "router.example",
                "subject-alt-name": "DNS:router.example",
                "key-usage": usage,
            },
        )
        rest("POST", "/certificate/sign", {".id": "srv"})
    for service in rest("GET", "/ip/service"):
        if service["name"] in ("api-ssl", "www-ssl") and "certificate" in service | {
            "certificate": ""
        }:
            rest(
                "PATCH",
                f"/ip/service/{service['.id']}",
                {"certificate": "srv", "disabled": "false"},
            )
    time.sleep(3)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with (
        socket.create_connection(("127.0.0.1", PORTS[443]), timeout=30) as sock,
        context.wrap_socket(sock) as tls,
    ):
        der = tls.getpeercert(binary_form=True)
    transport = paramiko.Transport(socket.create_connection(("127.0.0.1", SSH_PORT)))
    transport.start_client(timeout=30)
    key = transport.get_remote_server_key()
    transport.close()
    return {
        "fingerprint": hashlib.sha256(der).hexdigest(),
        "pem": ssl.DER_cert_to_PEM_cert(der),
        "host_key": f"{key.get_name()} {key.get_base64()}",
    }


def _connector(wanted):
    return connect(replace(wanted, address="127.0.0.1", port=PORTS[wanted.port]))


def _exporter(**kwargs):
    return export_config(**{**kwargs, "address": "127.0.0.1", "port": SSH_PORT})


STORED: list[bytes] = []


def _sink(*, installation_id, content: bytes) -> str:
    STORED.append(content)
    return "sealed"


PLUGIN = RouterOsPlugin(_sink, connector=_connector, exporter=_exporter)


@pytest.fixture(params=["api", "rest"])
def settings(request, router):
    return config(
        request.param,
        certificate_fingerprint=router["fingerprint"],
        read_timeout_seconds=60,
        ssh_host_key=router["host_key"],
    )


def rows(settings, resource: str, key: str | None = None) -> list:
    payload = {"resource": resource, **({"key": key} if key else {})}
    out = read(PLUGIN, "router.row.read.v1", payload, settings=settings)
    assert out.status is QueryStatus.SUCCEEDED, out.status
    return list(out.observation["rows"])


@pytest.mark.parametrize(
    ("capability", "payload", "name"),
    [
        ("router.system.read.v1", {}, "resource"),
        ("router.interface.read.v1", {}, "interfaces"),
        ("router.neighbor.list.v1", {}, "neighbors"),
        ("router.session.list.v1", {}, "sessions"),
        ("router.interface.rate.v1", {"interface": "ether1"}, "rate"),
    ],
)
def test_reads(settings, capability, payload, name) -> None:
    out = read(PLUGIN, capability, payload, settings=settings)
    assert out.status is QueryStatus.SUCCEEDED, out.status
    assert name in out.observation


# Every menu: what to add, and one field to change afterwards. Order matters:
# later rows use the OSPF instance and area made before them.
ROWS = [
    ("firewall_address_list", {"list": "blocked", "address": "198.51.100.7/32"},
     {"list": "paused"}),
    ("firewall_filter", {"chain": "forward", "action": "drop",
      "src-address": "198.51.100.7/32", "disabled": True}, {"action": "accept"}),
    ("firewall_nat", {"chain": "srcnat", "action": "masquerade", "disabled": True},
     {"disabled": False}),
    ("simple_queue", {"name": "owned-q", "target": "198.51.100.3",
      "max-limit": "10M/10M"}, {"max-limit": "20M/20M"}),
    ("ipv4_address", {"address": "198.51.100.1/30", "interface": "ether1"},
     {"disabled": True}),
    ("ipv6_address", {"address": "2001:db8::1/64", "interface": "ether1"},
     {"disabled": True}),
    ("ipv4_route", {"dst-address": "203.0.113.0/24", "gateway": "198.51.100.2"},
     {"distance": 5}),
    ("ipv6_route", {"dst-address": "2001:db8:1::/48", "gateway": "2001:db8::2"},
     {"distance": 5}),
    ("vlan_interface", {"name": "owned-vlan", "vlan-id": 100,
      "interface": "ether1"}, {"vlan-id": 101}),
    ("pppoe_server", {"service-name": "owned-svc", "interface": "ether1",
      "disabled": True}, {"max-mtu": 1480}),
    ("routing_filter_rule", {"chain": "owned-in", "rule": "accept"},
     {"rule": "reject"}),
    ("bgp_connection", {"name": "owned-bgp", "remote.address": "198.51.100.2",
      "remote.as": 64500, "instance": "lab", "local.role": "ebgp",
      "disabled": True}, {"remote.as": 64502}),
    ("ospf_instance", {"name": "owned-ospf", "version": 2,
      "router-id": "198.51.100.1", "disabled": True}, {"disabled": False}),
    ("ospf_area", {"name": "owned-area", "instance": "owned-ospf",
      "area-id": "0.0.0.1"}, {"type": "stub"}),
    ("ospf_interface_template", {"area": "owned-area", "interfaces": "ether1",
      "disabled": True}, {"cost": 20}),
]  # fmt: skip


@pytest.fixture(scope="module", params=["api", "rest"])
def transport(request, router):
    return config(
        request.param,
        certificate_fingerprint=router["fingerprint"],
        read_timeout_seconds=60,
    )


def test_every_menu_is_added_repeated_changed_and_removed(transport) -> None:
    key = f"row-{transport['transport']}"
    problems: list[str] = []
    added: list[tuple[str, dict]] = []
    if not rest("GET", "/routing/bgp/instance"):
        instance = {"name": "lab", "as": "64501", "router-id": "198.51.100.1"}
        rest("PUT", "/routing/bgp/instance", instance)
    for resource, values, change in ROWS:
        body = {"resource": resource, "key": key, "values": values, "expect": "absent"}
        first = apply(PLUGIN, "row.ensure", body, settings=transport)
        if first.status is not S.SUCCEEDED:
            problems.append(f"{resource} add {first.error_code}")
            continue
        again = apply(PLUGIN, "row.ensure", body, settings=transport)
        if (again.status, again.provider_operation_ref) != (
            S.SUCCEEDED,
            first.provider_operation_ref,
        ):
            problems.append(f"{resource} repeat {again.error_code}")
        changed = {
            **body,
            "values": {**values, **change},
            "expect": {f: v for f, v in values.items() if f in change} or values,
        }
        out = apply(PLUGIN, "row.ensure", changed, settings=transport)
        if out.status is not S.SUCCEEDED:
            problems.append(f"{resource} change {out.error_code}")
        if observe(PLUGIN, "row.ensure", changed, settings=transport).status is not (
            S.SUCCEEDED
        ):
            problems.append(f"{resource} observe")
        added.append((resource, changed["values"]))
    for resource, values in reversed(added):
        body = {"resource": resource, "key": key, "expect": values}
        out = apply(PLUGIN, "row.remove", body, settings=transport)
        if out.status is not S.SUCCEEDED or rows(transport, resource, key):
            problems.append(f"{resource} remove {out.error_code}")
    assert problems == []


def test_a_row_made_by_hand_is_never_touched(settings) -> None:
    hand = rest(
        "PUT",
        "/ip/firewall/address-list",
        {"list": f"hand-{settings['transport']}", "address": "198.51.100.9"},
    )
    body = {
        "resource": "firewall_address_list",
        "key": "k",
        "values": {"list": f"hand-{settings['transport']}", "address": "198.51.100.9"},
        "expect": "absent",
    }
    out = apply(PLUGIN, "row.ensure", body, settings=settings)
    assert out.status is S.TERMINAL, out.error_code  # the router has it already
    removed = {**body, "expect": {"address": "198.51.100.9"}}
    del removed["values"]
    assert apply(PLUGIN, "row.remove", removed, settings=settings).status is S.SUCCEEDED
    assert rest("GET", f"/ip/firewall/address-list/{hand['.id']}")
    rest("DELETE", f"/ip/firewall/address-list/{hand['.id']}")


def test_a_wireguard_peer_with_a_shared_key(settings) -> None:
    name = f"wg-{settings['transport']}"
    rest("PUT", "/interface/wireguard", {"name": name})
    key = base64.b64encode(os.urandom(32)).decode()
    shared = base64.b64encode(os.urandom(32)).decode()
    body = {
        "resource": "wireguard_peer",
        "key": name,
        "values": {
            "interface": name,
            "public-key": key,
            "allowed-address": "198.51.100.20/32",
            "preshared-key": {"secret_ref": "psk"},
        },
        "expect": "absent",
    }
    secrets = {"router_password": PASSWORD, "psk": shared}
    out = apply(PLUGIN, "row.ensure", body, settings=settings, secrets=secrets)
    assert (out.status, out.error_code) == (S.SUCCEEDED, None)
    seen = rows(settings, "wireguard_peer", name)
    assert shared not in str([dict(r["fields"]) for r in seen])
    assert not any("key" in f and "public" not in f for r in seen for f in r["fields"])


def test_a_real_session_is_ended_once_and_the_new_one_left(settings) -> None:
    name = f"login-{settings['transport']}"
    # The router dials itself: PPTP is what connects back to the same box.
    rest("POST", "/interface/pptp-server/server/set", {"enabled": "true"})
    rest(
        "PUT",
        "/ppp/secret",
        {
            "name": name,
            "password": "invented-ppp",
            "service": "pptp",
            "local-address": "198.51.100.129",
            "remote-address": "198.51.100.130",
        },
    )
    own = rest("GET", "/ip/address")[0]["address"].split("/")[0]
    client = rest(
        "PUT",
        "/interface/pptp-client",
        {
            "name": f"cli-{settings['transport']}",
            "connect-to": own,
            "user": name,
            "password": "invented-ppp",
            "disabled": "false",
        },
    )

    def session(other_than: str = "") -> dict[str, object]:
        for _ in range(90):
            out = read(
                PLUGIN, "router.session.list.v1", {"name": name}, settings=settings
            )
            for found in out.observation["sessions"]:
                if found["session-id"] != other_than:
                    return dict(found)
            time.sleep(1)
        raise AssertionError("no session")

    old = session()
    expect = {
        "name": name,
        "session_id": old["session-id"],
        "started": old["started"],
    }
    step = {"session": old[".id"], "expect": expect}
    skewed = {**step, "expect": {**expect, "started": int(old["started"]) - 120}}
    doubt = apply(PLUGIN, "session.end", skewed, settings=settings)
    assert (doubt.status, doubt.error_code) == (S.AMBIGUOUS, "session_unknown")
    assert session()["session-id"] == old["session-id"]
    first = apply(PLUGIN, "session.end", step, settings=settings)
    assert (first.status, first.error_code) == (S.SUCCEEDED, None)
    new = session(other_than=str(old["session-id"]))  # the client dials again
    again = apply(PLUGIN, "session.end", step, settings=settings)
    assert again.error_code == "session_already_gone"
    time.sleep(2)
    assert session()["session-id"] == new["session-id"]
    rest("DELETE", f"/interface/pptp-client/{client['.id']}")


@pytest.mark.parametrize("transport_name", ["api", "rest"])
def test_certificates_and_logins(router, transport_name) -> None:
    def system(**change):
        secrets = change.pop("secrets", None)
        settings = config(transport_name, read_timeout_seconds=60, **change)
        return read(
            PLUGIN, "router.system.read.v1", {}, settings=settings, secrets=secrets
        ).status

    pinned = router["fingerprint"]
    assert system(certificate_fingerprint=pinned) is QueryStatus.SUCCEEDED
    trusted = system(ca_certificate=router["pem"], server_name="router.example")
    assert trusted is QueryStatus.SUCCEEDED
    refused = QueryStatus.UNAUTHORIZED_PROVIDER_SESSION
    assert system() is refused
    assert system(certificate_fingerprint="0" * 64) is refused
    wrong = {"router_password": "invented-wrong"}
    assert system(certificate_fingerprint=pinned, secrets=wrong) is refused
    serial = rest("GET", "/system/license")["system-id"]
    assert system(tls=False, serial_number=serial) is QueryStatus.SUCCEEDED
    assert system(tls=False, serial_number="another-unit") is refused
    assert system(tls=False) is QueryStatus.INVALID_QUERY


def test_the_export_is_whole_and_sealed(router) -> None:
    settings = config(
        certificate_fingerprint=router["fingerprint"],
        ssh_host_key=router["host_key"],
        read_timeout_seconds=120,
    )
    STORED.clear()
    out = read(PLUGIN, "router.config.export.v1", {}, settings=settings)
    assert out.status is QueryStatus.SUCCEEDED, out.status
    assert STORED[0].startswith(b"#") and b"/ip service" in STORED[0]
    assert out.observation["bytes"] == len(STORED[0])
    other = config(ssh_host_key="ssh-rsa AAAAinvented")
    STORED.clear()
    refused = read(PLUGIN, "router.config.export.v1", {}, settings=other)
    assert refused.status is QueryStatus.UNAUTHORIZED_PROVIDER_SESSION and not STORED


# -- blocking one address -------------------------------------------------------


def _blocks(transport_name: str, router, **change: object):
    return config(
        transport_name,
        certificate_fingerprint=router["fingerprint"],
        read_timeout_seconds=60,
        block_lists=["blocked"],
        **change,
    )


def _entries(address: str, family: str = "ip") -> list[dict[str, str]]:
    rows = rest("GET", f"/{family}/firewall/address-list")
    return [r for r in rows if r["address"] == address]


@pytest.mark.parametrize(
    ("transport_name", "address", "v6"),
    [
        ("api", "198.51.100.77", "2001:db8::77"),
        ("rest", "198.51.100.78", "2001:db8::78"),
    ],
)
def test_a_block_on_the_real_router(router, transport_name, address, v6) -> None:
    settings = _blocks(transport_name, router)

    def order(operation: str, reference: str = "service-a", **change: object):
        body = {"list": "blocked", "address": address, "reference": reference, **change}
        return apply(PLUGIN, operation, body, settings=settings)

    assert order("block.add").status is S.SUCCEEDED
    both = order("block.add", "service-b")
    assert both.evidence["held_by"] == ["service-a", "service-b"]
    assert order("block.remove").error_code == "still_held"
    (row,) = _entries(address)
    assert row["comment"] == "owned:service-b"
    rest("PATCH", f"/ip/firewall/address-list/{row['.id']}", {"disabled": "true"})
    assert order("block.add", "service-b").error_code == "repaired"
    assert order("block.remove", "service-b").error_code is None
    assert order("block.remove", "service-b").error_code == "was_not_there"

    rest("PUT", "/ip/firewall/address-list", {"list": "blocked", "address": address})
    assert order("block.remove").error_code == "listed_not_ours"
    taken = order("block.remove", take_unmarked=True)
    assert taken.error_code == "removed_unmarked" and _entries(address) == []

    timed = {"list": "blocked", "address": address, "timeout": "1h"}
    rest("PUT", "/ip/firewall/address-list", {**timed, "comment": "owned:service-a"})
    assert order("block.add").error_code == "repaired"
    (lasting,) = _entries(address)
    assert lasting["dynamic"] == "false" and "timeout" not in lasting

    body = {"list": "blocked", "address": v6, "reference": "service-a"}
    assert apply(PLUGIN, "block.add", body, settings=settings).status is S.SUCCEEDED
    assert _entries(f"{v6}/128", "ipv6")
    found = read(PLUGIN, "router.block.find.v1", {"address": v6}, settings=settings)
    assert list(found.observation["entries"][0]["held_by"]) == ["service-a"]
    assert apply(PLUGIN, "block.remove", body, settings=settings).status is S.SUCCEEDED
    assert order("block.remove").status is S.SUCCEEDED

    own = rest("GET", "/ip/address")[0]["address"].split("/")[0]
    refused = apply(PLUGIN, "block.add", {**body, "address": own}, settings=settings)
    assert refused.error_code == "router_own_address"


def test_twenty_thousand_entries(router) -> None:
    """Times are printed; run with -s to see them."""
    add = (
        ":for i from=1 to=20000 do={/ip firewall address-list add list=blocked "
        "address=(198.18.0.0 + $i)}"
    )
    rest("POST", "/execute", {"script": add})
    deadline = time.monotonic() + 1500
    count = 0
    while count < 20000:
        assert time.monotonic() < deadline, f"only {count} entries"
        time.sleep(20)
        counted = rest("POST", "/ip/firewall/address-list/print", {"count-only": ""})
        count = int(counted["ret"])
    for transport_name in ("api", "rest"):
        settings = _blocks(transport_name, router)
        body = {
            "list": "blocked",
            "address": "203.0.113.200",
            "reference": "service-a",
        }
        send = partial(apply, PLUGIN, body=body, settings=settings)
        look = partial(
            read,
            PLUGIN,
            "router.block.find.v1",
            {"address": body["address"]},
            settings=settings,
        )
        calls = (
            ("block", partial(send, "block.add")),
            ("find", look),
            ("unblock", partial(send, "block.remove")),
        )
        times = {}
        for label, call in calls:
            start = time.monotonic()
            out = call()
            times[label] = round(time.monotonic() - start, 2)
            assert out.status in (S.SUCCEEDED, QueryStatus.SUCCEEDED), label
        print(f"20000 entries over {transport_name}: {times}")
        assert max(times.values()) < 30, times
