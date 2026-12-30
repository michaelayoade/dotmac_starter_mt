"""Owned rows, one session, lost answers, and what never leaves an answer."""

from __future__ import annotations

import threading

import pytest
from dotmac_connector_routeros import MANIFEST, PLUGIN
from dotmac_connector_routeros.changes import Refused, one_change
from dotmac_connector_routeros.connection import parse_router
from dotmac_connector_routeros.errors import Lost, NotSent
from dotmac_connector_routeros.resources import RESOURCES, differing
from dotmac_integration.conformance import assert_plugin_conforms
from dotmac_integration.spi import ProvisionResultStatus as Status
from dotmac_integration.spi import QueryStatus
from fake_router import Router
from ros_support import ADDRESS, SECRETS, apply, config, observe, read

LIST = "/ip/firewall/address-list"
PEERS = "/interface/wireguard/peers"
ENSURE = {
    "resource": "firewall_address_list",
    "key": "k1",
    "values": {"list": "blocked", "address": "198.51.100.7/32", "disabled": False},
    "expect": "absent",
}
REMOVE = {
    "resource": "firewall_address_list",
    "key": "k1",
    "expect": {"address": "198.51.100.7"},
}


def test_the_plugin_conforms() -> None:
    assert_plugin_conforms(PLUGIN)
    assert len(MANIFEST.capabilities) == 11


def test_the_thirteen_managed_menus_and_the_three_beside_them() -> None:
    assert len(RESOURCES) == 16
    assert all(spec.required <= spec.fields for spec in RESOURCES.values())


def test_a_row_is_added_with_the_mark_and_a_repeat_writes_nothing() -> None:
    router = Router()
    first = apply(router.plugin(), "row.ensure", ENSURE)
    assert first.status is Status.SUCCEEDED
    assert router.table(LIST)[0]["comment"] == "owned:k1"
    again = apply(router.plugin(), "row.ensure", ENSURE)
    assert again.status is Status.SUCCEEDED and len(router.writes) == 1


def test_a_row_without_our_mark_is_never_touched() -> None:
    router = Router()
    hand = {"list": "blocked", "address": "198.51.100.7", "comment": "by hand"}
    router.put(LIST, **hand)
    router.put(LIST, **{**hand, "comment": "other:k1"})
    before = router.table(LIST)
    removed = apply(router.plugin(), "row.remove", REMOVE)
    assert removed.status is Status.SUCCEEDED and router.writes == []
    apply(router.plugin(), "row.ensure", ENSURE)
    assert router.table(LIST)[:2] == before


def test_a_changed_or_missing_row_is_not_overwritten() -> None:
    router = Router()
    router.put(LIST, list="blocked", address="198.51.100.9", comment="owned:k1")
    newer = apply(router.plugin(), "row.ensure", ENSURE)
    assert (newer.status, newer.error_code) == (Status.TERMINAL, "state_differs")
    gone = apply(router.plugin(), "row.remove", REMOVE)
    assert gone.error_code == "state_differs" and router.writes == []


def _marked(router: Router, *addresses: str) -> None:
    for address in addresses:
        router.put(LIST, list="blocked", address=address, comment="owned:k1")


def test_duplicate_marks_are_cleaned_up_by_removing() -> None:
    router = Router()
    _marked(router, "198.51.100.7", "198.51.100.7", "198.51.100.8")
    out = apply(router.plugin(), "row.remove", REMOVE)
    assert (out.status, out.error_code) == (
        Status.SUCCEEDED,
        "others_with_mark_remain",
    )
    assert [r["address"] for r in router.table(LIST)] == ["198.51.100.8"]


def test_identical_copies_are_reduced_to_one_by_the_next_ensure() -> None:
    router = Router()
    values = {"list": "blocked", "address": "198.51.100.7"}
    for _ in range(3):
        router.put(LIST, **values, comment="owned:k1")
    body = {**ENSURE, "values": values}
    out = apply(router.plugin(), "row.ensure", body)
    assert (out.status, out.error_code) == (Status.SUCCEEDED, "duplicates_removed")
    assert len(router.table(LIST)) == 1


def test_copies_that_differ_are_not_guessed_at() -> None:
    router = Router()
    _marked(router, "198.51.100.7", "198.51.100.8")
    out = apply(router.plugin(), "row.ensure", ENSURE)
    assert out.error_code == "duplicate_mark" and router.writes == []


def test_only_the_differing_fields_are_set() -> None:
    router = Router()
    router.put(LIST, list="blocked", address="198.51.100.7", comment="owned:k1")
    body = {
        **ENSURE,
        "values": {**ENSURE["values"], "list": "paused"},
        "expect": {"list": "blocked"},
    }
    assert apply(router.plugin(), "row.ensure", body).status is Status.SUCCEEDED
    assert router.writes == [("set", LIST)]


@pytest.mark.parametrize(
    ("fault", "status", "writes"),
    [
        ("lose_answer", Status.SUCCEEDED, 1),
        ("lose_request", Status.AMBIGUOUS, 1),
        ("slow_read_back", Status.AMBIGUOUS, 1),
        ("refuse", Status.TERMINAL, 1),
        ("offline", Status.RETRYABLE, 0),
        ("wrong_login", Status.RETRYABLE, 0),
    ],
)
def test_faults(fault: str, status: Status, writes: int) -> None:
    router = Router()
    setattr(router, fault, True)
    out = apply(router.plugin(), "row.ensure", ENSURE)
    assert out.status is status, out.error_code
    assert len(router.writes) == writes  # never sent a second time


def test_after_a_lost_request_observing_does_not_send() -> None:
    router = Router()
    router.lose_request = True
    apply(router.plugin(), "row.ensure", ENSURE)
    seen = observe(router.plugin(), "row.ensure", ENSURE)
    assert seen.status is Status.NOT_FOUND and len(router.writes) == 1


#: 12:00:00 at +01:00 on 22 December 2026, less 1h2m3s.
STARTED = 1_797_937_200 - 3723


def _session(router: Router, login: str = "login-one", number: str = "81") -> str:
    return router.put(
        "/ppp/active", name=login, uptime="1h2m3s", **{"session-id": f"0x{number}"}
    )


def _session_step(row_id: str, **change: object) -> dict[str, object]:
    expect = {
        "name": "login-one",
        "session_id": "0x81",
        "started": STARTED,
        **change,
    }
    return {"session": row_id, "expect": expect}


def test_a_session_is_ended_by_number_and_a_retry_leaves_the_new_one() -> None:
    router = Router()
    old = _session(router)
    router.lose_answer = True
    step = _session_step(old)
    first = apply(router.plugin(), "session.end", step)
    assert (first.status, first.error_code) == (Status.SUCCEEDED, None)
    new = _session(router, number="82")  # the customer reconnects
    again = apply(router.plugin(), "session.end", step)
    assert again.error_code == "session_already_gone"
    assert observe(router.plugin(), "session.end", step).status is Status.SUCCEEDED
    assert [r[".id"] for r in router.table("/ppp/active")] == [new]
    assert len(router.writes) == 1


def test_another_session_under_the_same_number_is_left() -> None:
    router = Router()
    row = _session(router)  # same number as before a restart
    out = apply(router.plugin(), "session.end", _session_step(row, session_id="0x99"))
    assert (out.status, out.error_code) == (Status.SUCCEEDED, "session_already_gone")
    assert router.writes == []


@pytest.mark.parametrize(
    "change",
    [
        {"name": "login-two"},
        {"started": STARTED - 120},
        {"started": STARTED + 120},
    ],
)
def test_a_session_in_doubt_is_unknown_not_gone(change) -> None:
    router = Router()
    step = _session_step(_session(router), **change)
    for ask in (apply, observe):
        out = ask(router.plugin(), "session.end", step)
        assert (out.status, out.error_code) == (Status.AMBIGUOUS, "session_unknown")
    assert router.writes == []


def test_a_router_without_a_readable_clock_is_unknown() -> None:
    router = Router()
    step = _session_step(_session(router))
    router.tables["/system/clock"] = []
    out = apply(router.plugin(), "session.end", step)
    assert (out.status, out.error_code) == (Status.AMBIGUOUS, "session_unknown")
    assert router.writes == []
    seen = read(router.plugin(), "router.session.list.v1", {})
    assert seen.observation["sessions"][0]["started"] is None


def test_the_workers_clock_takes_no_part(monkeypatch) -> None:
    router = Router()
    row = _session(router)
    monkeypatch.setattr("time.time", lambda: 0.0)
    seen = read(router.plugin(), "router.session.list.v1", {})
    assert seen.observation["sessions"][0]["started"] == STARTED
    out = apply(router.plugin(), "session.end", _session_step(row))
    assert (out.status, out.error_code) == (Status.SUCCEEDED, None)


PEER = {
    "interface": "wg1",
    "public-key": "peer-public",
    "allowed-address": "198.51.100.2/32",
    "preshared-key": {"secret_ref": "psk"},
}
PEER_STEP = {"resource": "wireguard_peer", "key": "p", "values": PEER,
             "expect": "absent"}  # fmt: skip
PEER_SECRETS = {**SECRETS, "psk": "planted-shared-key"}


def test_a_secret_goes_by_reference_and_never_comes_back() -> None:
    router = Router()
    out = apply(router.plugin(), "row.ensure", PEER_STEP, secrets=PEER_SECRETS)
    assert (out.status, out.error_code) == (Status.SUCCEEDED, None)
    assert router.table(PEERS)[0]["preshared-key"] == "planted-shared-key"
    seen = read(
        router.plugin(),
        "router.row.read.v1",
        {"resource": "wireguard_peer", "key": "p", "values": PEER},
        secrets=PEER_SECRETS,
    )
    assert seen.observation["would"]["action"] == "none"
    assert "planted-shared-key" not in str(dict(seen.observation["rows"][0]["fields"]))
    plain = {**PEER_STEP, "values": {**PEER, "preshared-key": "planted-shared-key"}}
    assert apply(router.plugin(), "row.ensure", plain).error_code == "invalid_step"


def test_a_secret_the_router_does_not_show_is_sent_and_not_called_checked() -> None:
    router = Router()
    router.hides = {"preshared-key"}
    for turn in (1, 2):  # a repeat gives it again: nothing shows it arrived
        step = PEER_STEP if turn == 1 else {**PEER_STEP, "expect": {"interface": "wg1"}}
        out = apply(router.plugin(), "row.ensure", step, secrets=PEER_SECRETS)
        assert out.status is Status.SUCCEEDED, out.error_code
        assert out.error_code == "accepted_value_not_checkable"
        assert len(router.writes) == turn
    seen = observe(router.plugin(), "row.ensure", PEER_STEP, secrets=PEER_SECRETS)
    assert (seen.status, seen.error_code) == (Status.NOT_FOUND, "cannot_tell")
    router.lose_answer = True
    again = {**PEER_STEP, "expect": {"interface": "wg1"}}
    lost = apply(router.plugin(), "row.ensure", again, secrets=PEER_SECRETS)
    assert lost.status is Status.AMBIGUOUS


@pytest.mark.parametrize(
    "body",
    [
        {**ENSURE, "resource": "user"},
        {**ENSURE, "values": {**ENSURE["values"], "comment": "x"}},
        {**ENSURE, "values": {"list": "blocked"}},
        {**ENSURE, "key": "k 1"},
        {**ENSURE, "command": "/system/reboot"},
    ],
)
def test_nothing_outside_the_typed_rows_is_accepted(body: dict) -> None:
    router = Router()
    out = apply(router.plugin(), "row.ensure", body)
    assert out.error_code == "invalid_step" and router.writes == []


def test_the_preview_says_what_would_happen() -> None:
    router = Router()
    router.put(LIST, list="blocked", address="198.51.100.7", comment="hand")
    payload = {"resource": "firewall_address_list", "key": "k1",
               "values": ENSURE["values"]}  # fmt: skip
    seen = read(router.plugin(), "router.row.read.v1", payload)
    assert seen.observation["would"]["action"] == "add"
    everything = read(
        router.plugin(), "router.row.read.v1", {"resource": "firewall_address_list"}
    )
    assert everything.observation["rows"][0]["ours"] is False


def test_sessions_and_rate() -> None:
    router = Router()
    router.put("/ppp/active", name="a", password="planted")  # noqa: S106
    router.put("/ppp/active", name="b")
    seen = read(router.plugin(), "router.session.list.v1", {"name": "a"})
    assert len(seen.observation["sessions"]) == 1
    assert "password" not in seen.observation["sessions"][0]
    rate = read(router.plugin(), "router.interface.rate.v1", {"interface": "ether1"})
    assert rate.observation["rate"]["rx-bits-per-second"] == "8"


def _impatient() -> dict[str, object]:
    return config(change_wait_seconds=1)


def test_one_change_at_a_time_per_router() -> None:
    held, release = threading.Event(), threading.Event()

    def holder() -> None:
        with one_change(f"{ADDRESS}:8729"):
            held.set()
            release.wait(10)

    thread = threading.Thread(target=holder)
    thread.start()
    held.wait(10)
    router = Router()
    out = apply(router.plugin(), "row.ensure", ENSURE, settings=_impatient())
    release.set()
    thread.join()
    assert (out.status, out.error_code) == (Status.RETRYABLE, "router_busy")
    assert router.writes == []
    with pytest.raises(Refused), one_change("x"), one_change("x"):
        pass


@pytest.mark.parametrize(
    "change",
    [
        {"address": "127.0.0.1"},
        {"address": "169.254.169.254"},
        {"address": "203.0.113.9"},  # outside the bound range
        {"address": "router.example"},
        {"port": 22022},
        {"tls": "no"},
        {"certificate_fingerprint": "abc"},
        {"owner_mark": "a:b"},
        {"transport": "telnet"},
    ],
)
def test_a_wrong_configuration_reaches_no_router(change: dict) -> None:
    router = Router()
    settings = {**config(), **change}
    out = read(router.plugin(), "router.system.read.v1", {}, settings=settings)
    assert out.status is not QueryStatus.SUCCEEDED
    assert apply(router.plugin(), "row.ensure", ENSURE, settings=settings).status in {
        Status.TERMINAL,
        Status.RETRYABLE,
    }
    assert router.writes == []


def test_plain_text_is_never_sent_to_a_public_address() -> None:
    public = ".".join(["8", "8", "8", "8"])
    settings = config(tls=False, address=public)
    settings["_network_targets"] = [
        {"cidr": f"{public}/32", "protocol": "tcp", "first_port": 8728,
         "last_port": 8728}
    ]  # fmt: skip
    out = read(Router().plugin(), "router.system.read.v1", {}, settings=settings)
    assert out.status is QueryStatus.INVALID_QUERY


# -- the export ----------------------------------------------------------------

_PLANTED = "planted-export-secret"


def _export(sink=None, error: Exception | None = None):
    stored: list[bytes] = []
    calls: list[dict] = []

    def exporter(**kwargs):
        calls.append(kwargs)
        if error:
            raise error
        return f"# export\n/x set secret={_PLANTED}\n"

    def keep(*, installation_id, content):
        stored.append(content)
        return "sealed-1"

    plugin = Router().plugin(exporter=exporter, export_sink=sink or keep)
    settings = config(ssh_host_key="ssh-rsa AAAAexample")
    return plugin, settings, stored, calls


def test_an_export_goes_only_to_the_sealed_store() -> None:
    plugin, settings, stored, calls = _export()
    out = read(plugin, "router.config.export.v1", {}, settings=settings)
    assert set(out.observation) == {"reference", "sha256", "bytes", "lines"}
    assert _PLANTED.encode() in stored[0] and _PLANTED not in repr(out)
    assert calls[0]["show_sensitive"] is False and calls[0]["port"] == 22


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (Lost("export_incomplete"), QueryStatus.MALFORMED_PROVIDER_RESPONSE),
        (NotSent("host_key_mismatch"), QueryStatus.UNAUTHORIZED_PROVIDER_SESSION),
        (Lost("read_timeout"), QueryStatus.TIMEOUT),
    ],
)
def test_a_failed_export_stores_nothing(error, status, caplog) -> None:
    plugin, settings, stored, _ = _export(error=error)
    out = read(plugin, "router.config.export.v1", {}, settings=settings)
    assert out.status is status and not stored and _PLANTED not in caplog.text


def test_without_a_store_or_a_pinned_host_key_there_is_no_export(caplog) -> None:
    def broken(*, installation_id, content):
        raise RuntimeError(_PLANTED)

    plugin, settings, _, _ = _export(sink=broken)
    out = read(plugin, "router.config.export.v1", {}, settings=settings)
    assert out.status is QueryStatus.PROVIDER_UNAVAILABLE
    assert _PLANTED not in repr(out) + caplog.text
    bare = read(PLUGIN, "router.config.export.v1", {}, settings=settings)
    assert bare.status is QueryStatus.PROVIDER_UNAVAILABLE
    plugin, _, _, calls = _export()
    unpinned = read(plugin, "router.config.export.v1", {}, settings=config())
    assert unpinned.status is QueryStatus.INVALID_QUERY and not calls


def test_values_are_compared_the_way_the_router_writes_them() -> None:
    row = {"target": "198.51.100.3/32", "max-limit": "10000000/10000000"}
    wished = {"target": "198.51.100.3", "max-limit": "10M/10M"}
    assert differing("simple_queue", row, wished) == []
    assert differing("simple_queue", row, {"max-limit": "20M/20M"}) == ["max-limit"]


def _bgp(**values: object) -> dict[str, object]:
    wished = {
        "name": "peer",
        "remote.address": "198.51.100.2",
        "remote.as": 64500,
        "local.role": "ebgp",
        **values,
    }
    return {"resource": "bgp_connection", "key": "p1", "values": wished,
            "expect": "absent"}  # fmt: skip


@pytest.mark.parametrize(
    ("version", "values", "code"),
    [
        ("7.16.2 (stable)", {"as": 64501}, None),
        ("7.19.1 (stable)", {"as": 64501}, None),
        ("7.20.8 (long-term)", {"instance": "main"}, None),
        ("7.24.8 (long-term)", {"instance": "main", "as": 64501}, None),
        ("7.20.8 (long-term)", {"as": 64501}, "bgp_instance_required"),
        ("7.19.1 (stable)", {"instance": "main"}, "bgp_instance_unsupported"),
        ("6.49.18 (long-term)", {"as": 64501}, "router_version_unsupported"),
        ("", {"as": 64501}, "router_version_unsupported"),
        ("7.24.8", {"local.as": 64501, "instance": "main"}, "invalid_step"),
    ],
)
def test_a_bgp_connection_follows_the_routers_version(
    version: str, values: dict[str, object], code: str | None
) -> None:
    router = Router()
    router.tables["/system/resource"] = [{"version": version}]
    result = apply(router.plugin(), "row.ensure", _bgp(**values))
    assert result.error_code == code
    assert result.status is (Status.SUCCEEDED if code is None else Status.TERMINAL)
    assert bool(router.writes) is (code is None)


@pytest.mark.parametrize("tls", [True, False])
def test_plain_tcp_is_off_unless_stated_and_is_said_aloud(tls: bool) -> None:
    named = {"address": "192.0.2.30", "serial_number": "unit-a", "tls": tls}
    settings = config(**named, _network_targets=[
        {"cidr": "192.0.2.0/24", "protocol": "tcp", "first_port": p, "last_port": p}
        for p in (8728, 8729)
    ])  # fmt: skip
    plugin = Router().plugin()
    codes = [
        found.code
        for found in plugin.validate_connection(config=settings, secrets=SECRETS)
    ]
    seen = read(plugin, "router.system.read.v1", {}, settings=settings).observation
    assert ("plain_tcp_unencrypted" in codes) is not tls
    assert ("warnings" in seen) is not tls
    unstated = {k: v for k, v in config().items() if k != "tls"}
    assert parse_router(unstated, SECRETS).trust.tls is True


def test_plain_tcp_needs_the_routers_serial_number() -> None:
    settings = config(tls=False, address="192.0.2.30")
    found = Router().plugin().validate_connection(config=settings, secrets=SECRETS)
    assert [d.code for d in found] == ["serial_required"]


def test_two_changes_to_one_router_run_one_after_the_other() -> None:
    held, release, order = threading.Event(), threading.Event(), []

    def holder() -> None:
        with one_change(f"{ADDRESS}:8729"):
            held.set()
            release.wait(10)
            order.append("first")

    thread = threading.Thread(target=holder)
    thread.start()
    held.wait(10)
    threading.Timer(0.3, release.set).start()
    out = apply(Router().plugin(), "row.ensure", ENSURE)
    order.append("second")
    thread.join()
    assert out.status is Status.SUCCEEDED and order == ["first", "second"]
