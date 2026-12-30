"""Every fixed read, what a bad reply turns into, and the session limit."""

from __future__ import annotations

from dataclasses import replace

import pytest
from dotmac_connector_olt_cli import MANIFEST, PLUGIN, TransportError
from dotmac_connector_olt_cli import transport as ssh
from dotmac_device_cli import builtin_registry
from dotmac_device_cli.core.limiter import slot_key
from dotmac_device_cli.core.results import Unreadable
from dotmac_device_cli.core.session import CliSession
from dotmac_device_cli.testing import FakeClock, InMemoryLockBackend, ReplayChannel
from dotmac_integration.conformance import assert_plugin_conforms
from dotmac_integration.spi import QueryStatus
from olt_support import CONFIG, MODES, SECRETS, ask, build, reply

LIST = "olt.ont.list.v1"
ONT = "olt.ont.read.v1"
NEW = "olt.ont.discovered.v1"
PROFILES = "olt.profile.list.v1"
EXPORT = "olt.config.export.v1"
ALL_PARTS = {"ont": "0/2/1 0", "parts": ["detail", "optical", "service_ports"]}
ONT_REPLIES = {
    "display ont info 0/2 1 0": reply("ont_detail/normal"),
    "display ont optical-info": reply("ont_optical/normal"),
    "display service-port": reply("service_ports/normal"),
}


def test_the_plugin_conforms() -> None:
    assert_plugin_conforms(PLUGIN)
    assert len(MANIFEST.capabilities) == 5


def test_one_ont_is_read_in_one_session() -> None:
    plugin, device, backend = build(ONT_REPLIES)
    result = ask(plugin, ONT, ALL_PARTS)
    assert result.status is QueryStatus.SUCCEEDED
    seen = result.observation
    assert seen["detail"]["value"]["serial"] == "4857544300000001"
    assert seen["optical"]["value"]["rx_dbm"] == -20.13
    assert [p["index"] for p in seen["service_ports"]["value"]] == [27, 28]
    assert len(device.logins) == 1 and device.closed == 1
    assert device.channels[0].sent[-1] == "quit\n"  # logged out
    assert backend.held_exclusive() == set()


def test_port_list_new_onts_and_profiles() -> None:
    plugin, _, _ = build({"display ont info 0/2": reply("ont_inventory/normal")})
    onts = ask(plugin, LIST, {"port": "0/2/1"}).observation["onts"]["value"]
    assert [o["ref"] for o in onts] == ["0/2/1 0", "0/2/1 1", "0/2/1 2"]
    plugin, _, _ = build({"display ont autofind": reply("new_onts/normal")})
    assert len(ask(plugin, NEW, {}).observation["onts"]["value"]) == 2
    plugin, device, _ = build(
        {"display ont-srvprofile": reply("service_profiles/normal")}
    )
    found = ask(plugin, PROFILES, {"kind": "service"}).observation["profiles"]
    assert [p["name"] for p in found["value"]] == ["Default", "Plan-A"]
    assert device.commands == ["display ont-srvprofile gpon all"]


def test_the_devices_own_none_is_an_empty_list() -> None:
    plugin, _, _ = build({"display ont autofind": reply("new_onts/none")})
    result = ask(plugin, NEW, {})
    assert result.status is QueryStatus.SUCCEEDED
    assert result.observation["onts"]["value"] == ()


def test_an_ont_the_device_does_not_have_is_not_found() -> None:
    plugin, _, _ = build({"display ont info": reply("ont_detail/absent")})
    result = ask(plugin, ONT, {"ont": "0/2/1 0"})
    assert result.status is QueryStatus.NOT_FOUND and result.observation is None


_CUTS = [
    (LIST, {"port": "0/2/1"}, "display ont info", "ont_inventory/normal"),
    (NEW, {}, "display ont autofind", "new_onts/normal"),
    (PROFILES, {"kind": "line"}, "display ont-line", "line_profiles/normal"),
    (ONT, {"ont": "0/2/1 0"}, "display ont info", "ont_detail/normal"),
    (ONT, {"ont": "0/2/1 0", "parts": ["optical"]}, "display ont optical",
     "ont_optical/normal"),
    (ONT, {"ont": "0/2/1 0", "parts": ["service_ports"]}, "display service",
     "service_ports/normal"),
]  # fmt: skip


@pytest.mark.parametrize(("capability", "payload", "prefix", "case"), _CUTS)
def test_a_reply_cut_at_any_line_is_never_a_shorter_answer(
    capability: str, payload: dict[str, object], prefix: str, case: str
) -> None:
    lines = reply(case).split("\n")
    prompt = lines[-1]
    whole = ask(build({prefix: reply(case)})[0], capability, payload)
    assert whole.status is QueryStatus.SUCCEEDED
    body = [i for i, line in enumerate(lines[:-1]) if line.strip()]
    for index in range(1, body[-1] + 1):
        for ending in (f"\n{prompt}", ""):  # with the prompt, and a dead line
            cut = "\n".join(lines[:index]) + ending
            result = ask(build({prefix: cut})[0], capability, payload)
            if result.status is QueryStatus.SUCCEEDED:
                assert result.observation == whole.observation, (index, ending)


def test_one_unreadable_part_is_named_and_the_others_stand() -> None:
    replies = {**ONT_REPLIES, "display ont optical-info": reply("ont_optical/offline")}
    plugin, _, _ = build(replies)
    seen = ask(plugin, ONT, ALL_PARTS).observation
    assert seen["detail"]["readable"] and seen["service_ports"]["readable"]
    assert dict(seen["optical"]) == {
        "readable": False,
        "reason": "unrecognized_response",
    }


def test_a_refused_interface_types_nothing_more() -> None:
    plugin, device, _ = build(ONT_REPLIES)

    def refused(**login):
        channel, close = device(**login)
        channel.modes = {"config\n": "lab-olt(config)#"}
        channel.default_reply = "{command}\n  % Unknown command\n\nlab-olt(config)#"
        return channel, close

    plugin._reads._open = refused
    result = ask(plugin, ONT, {"ont": "0/2/1 0", "parts": ["optical"]})
    assert result.status is QueryStatus.MALFORMED_PROVIDER_RESPONSE
    assert "quit\n" not in device.channels[0].sent
    assert device.closed == 1


def test_a_device_that_stops_answering_times_out_and_frees_the_slot() -> None:
    plugin, device, backend = build({"display": "{command}\n  no prompt follows"})
    result = ask(plugin, NEW, {})
    assert result.status is QueryStatus.TIMEOUT
    assert device.closed == 1 and backend.held_exclusive() == set()


@pytest.mark.parametrize(
    ("code", "status"),
    [
        (ssh.LOGIN_REFUSED, QueryStatus.UNAUTHORIZED_PROVIDER_SESSION),
        (ssh.HOST_KEY_REFUSED, QueryStatus.UNAUTHORIZED_PROVIDER_SESSION),
        (ssh.CONNECTION_FAILED, QueryStatus.PROVIDER_UNAVAILABLE),
        (ssh.TIMED_OUT, QueryStatus.TIMEOUT),
    ],
)
def test_a_failed_login_is_closed_and_frees_the_slot(
    code: str, status: QueryStatus
) -> None:
    plugin, _, backend = build({})

    def fail(**_login):
        raise TransportError(code)

    plugin._reads._open = fail
    assert ask(plugin, NEW, {}).status is status
    assert backend.held_exclusive() == set()


@pytest.mark.parametrize(("model", "firmware", "slots"), [
    ("MA5608T", "V800R013C00", 2),
    ("MA5800-X2", "V100R019C00", 4),
])  # fmt: skip
def test_the_session_after_the_last_slot_is_refused(
    model: str, firmware: str, slots: int
) -> None:
    profile = builtin_registry().resolve("huawei", model, firmware)
    assert profile.limits.session_slots == slots
    backend = InMemoryLockBackend()
    plugin, device, _ = build({"display ont autofind": reply("new_onts/none")}, backend)
    other = backend.store()
    config = {**CONFIG, "model": model, "firmware": firmware, "wait_seconds": 0}
    for index in range(slots - 1):
        assert other.try_lock(slot_key("device-one", index))
    assert ask(plugin, NEW, {}, config=config).status is QueryStatus.SUCCEEDED
    assert other.try_lock(slot_key("device-one", slots - 1))
    result = ask(plugin, NEW, {}, config=config)
    assert result.status is QueryStatus.PROVIDER_UNAVAILABLE
    assert len(device.logins) == 1  # refused before any socket


def test_background_leaves_the_reserved_slot_alone() -> None:
    backend = InMemoryLockBackend()
    plugin, device, _ = build({"display ont autofind": reply("new_onts/none")}, backend)
    other = backend.store()
    for index in range(3):
        assert other.try_lock(slot_key("device-one", index))
    result = ask(plugin, NEW, {"urgency": "background"})
    assert result.status is QueryStatus.PROVIDER_UNAVAILABLE and not device.logins
    assert ask(plugin, NEW, {}).status is QueryStatus.SUCCEEDED


# ── the configuration export: whole, sealed, and never in an answer ─────────

_PLANTED = "planted-device-secret"
_CONFIG_REPLY = (
    "{command}\n#\n snmp-agent community read " + _PLANTED + "\nreturn\n\nlab-olt#"
)


class _Sink:
    def __init__(self, error: Exception | None = None) -> None:
        self.stored: list[bytes] = []
        self.error = error

    def __call__(self, *, installation_id, content: bytes) -> str:
        if self.error:
            raise self.error
        self.stored.append(content)
        return "sealed-1"


def _exporting(reply_text: str, sink: _Sink | None):
    plugin, device, backend = build({"display current": reply_text})
    plugin._reads._sink = sink
    return plugin, device, backend


def test_an_export_goes_to_the_sealed_store_and_only_a_receipt_comes_back() -> None:
    sink = _Sink()
    plugin, device, backend = _exporting(_CONFIG_REPLY, sink)
    result = ask(plugin, EXPORT, {})
    assert result.status is QueryStatus.SUCCEEDED
    assert set(result.observation) == {"reference", "sha256", "bytes", "lines"}
    assert result.observation["reference"] == "sealed-1"
    assert result.observation["lines"] == 3
    assert _PLANTED.encode() in sink.stored[0] and sink.stored[0].endswith(b"return\n")
    assert _PLANTED not in repr(result)
    assert device.commands == ["display current-configuration"]
    assert backend.held_exclusive() == set()


@pytest.mark.parametrize(
    "reply_text",
    [
        _CONFIG_REPLY.replace("return\n", ""),
        _CONFIG_REPLY.replace("\n\nlab-olt#", ""),
        "{command}\n  Failure: " + _PLANTED + "\n\nlab-olt#",
    ],
)
def test_a_partial_or_refused_export_is_stored_nowhere_and_quoted_nowhere(
    reply_text: str, caplog: pytest.LogCaptureFixture
) -> None:
    sink = _Sink()
    plugin, _, _ = _exporting(reply_text, sink)
    result = ask(plugin, EXPORT, {})
    assert result.status is not QueryStatus.SUCCEEDED and result.observation is None
    assert not sink.stored
    assert _PLANTED not in repr(result) + caplog.text


def test_a_failing_store_does_not_echo_what_it_was_given(
    caplog: pytest.LogCaptureFixture,
) -> None:
    plugin, _, _ = _exporting(_CONFIG_REPLY, _Sink(RuntimeError(_PLANTED)))
    result = ask(plugin, EXPORT, {})
    assert result.status is QueryStatus.PROVIDER_UNAVAILABLE
    assert _PLANTED not in repr(result) + caplog.text


_PAGED = (
    "{command}\n#\n first " + _PLANTED + "\n  ---- More ( Press 'Q' to break ) ----"
    "\n second\nreturn\n\nlab-olt#"
)


def test_a_paged_export_is_paged_through_and_stored_whole() -> None:
    sink = _Sink()
    plugin, device, _ = _exporting(_PAGED, sink)
    assert ask(plugin, EXPORT, {}).status is QueryStatus.SUCCEEDED
    assert b"first" in sink.stored[0] and b"second" in sink.stored[0]
    assert b"More" not in sink.stored[0]
    assert " " in device.channels[0].sent


def test_a_connection_cut_during_an_export_stores_and_quotes_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink = _Sink()
    plugin, device, backend = _exporting(_PAGED.split("\n second")[0], sink)

    def cut(**login: object):
        channel, close = device(**login)
        channel.eof_after_answer = True
        return channel, close

    plugin._reads._open = cut
    result = ask(plugin, EXPORT, {})
    assert result.status is QueryStatus.PROVIDER_UNAVAILABLE
    assert not sink.stored and backend.held_exclusive() == set()
    assert _PLANTED not in repr(result) + caplog.text


@pytest.mark.parametrize("reply_text", [_CONFIG_REPLY, _PAGED])
def test_an_export_over_the_size_limit_is_refused_not_shortened(
    reply_text: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    attach = CliSession.attach.__func__

    def small(cls, channel, profile, **kwargs):
        templates = dict(profile.read_templates)
        templates["config_export"] = replace(templates["config_export"], max_bytes=40)
        return attach(
            cls, channel, replace(profile, read_templates=templates), **kwargs
        )

    monkeypatch.setattr(CliSession, "attach", classmethod(small))
    sink = _Sink()
    plugin, _, _ = _exporting(reply_text, sink)
    result = ask(plugin, EXPORT, {})
    assert result.status is QueryStatus.MALFORMED_PROVIDER_RESPONSE
    assert not sink.stored and _PLANTED not in repr(result) + caplog.text


def test_without_a_sealed_store_the_device_is_not_even_opened() -> None:
    plugin, device, _ = _exporting(_CONFIG_REPLY, None)
    assert ask(plugin, EXPORT, {}).status is QueryStatus.PROVIDER_UNAVAILABLE
    assert not device.logins


def test_a_firmware_without_a_profile_is_refused() -> None:
    plugin, device, _ = build({})
    config = {**CONFIG, "firmware": "V100R022C00"}
    assert ask(plugin, NEW, {}, config=config).status is QueryStatus.INVALID_QUERY
    assert not device.logins


def test_without_a_shared_lock_store_nothing_is_read() -> None:
    result = ask(PLUGIN, NEW, {})
    assert result.status is QueryStatus.PROVIDER_UNAVAILABLE


@pytest.mark.parametrize(
    ("capability", "payload"),
    [
        (NEW, {"command": "display version"}),
        (LIST, {"port": "0/2/1; reboot"}),
        (LIST, {"port": "0/2/1 0"}),
        (ONT, {"ont": "0/2/1"}),
        (ONT, {"ont": "0/2/1 0", "parts": ["running_config"]}),
        (PROFILES, {"kind": "dba"}),
        (NEW, {"urgency": "write"}),
    ],
)
def test_nothing_outside_the_fixed_reads_is_accepted(
    capability: str, payload: dict[str, object]
) -> None:
    plugin, device, _ = build({})
    assert ask(plugin, capability, payload).status is QueryStatus.INVALID_QUERY
    assert not device.logins


@pytest.mark.parametrize(
    "change",
    [
        {"address": "127.0.0.1"},
        {"address": "169.254.169.254"},
        {"address": "198.51.100.1"},  # outside the bound range
        {"address": "olt.example"},
        {"port": 23},
        {"model": "MA9999"},
        {"host_key": ""},
        {"limiter_key": ""},
        {"_network_targets": []},
    ],
)
def test_a_wrong_connection_is_refused_before_any_login(change: dict) -> None:
    plugin, device, _ = build({})
    result = ask(plugin, NEW, {}, config={**CONFIG, **change})
    assert result.status is QueryStatus.INVALID_QUERY and not device.logins


def test_no_password_no_login() -> None:
    plugin, device, _ = build({})
    result = ask(plugin, NEW, {}, secrets={})
    assert result.status is QueryStatus.UNAUTHORIZED_PROVIDER_SESSION
    assert not device.logins
    (finding,) = plugin.validate_connection(config=dict(CONFIG), secrets=SECRETS)
    assert finding.ok


# ── replies in the forms seen on real OLTs ─────────────────────────────────
# Every reply below is MADE FROM A DESCRIPTION, NOT CAPTURED.

_OPTICAL = "display ont optical-info 1 0"
_ONLY_OPTICAL = {"ont": "0/2/1 0", "parts": ["optical"]}
_AFTER = "\n\nlab-olt(config-if-gpon-0/2)#"
_REJECTED = "% Unknown command, the error locates at '^'"


def _collapsed(line: str) -> str:
    return line.replace(" ", "")


def _levels(rx: str, tx: str, olt: str) -> str:
    rule = "  " + "-" * 40
    return (
        f"\n{rule}\n  Rx optical power(dBm) : {rx}\n"
        f"  Tx optical power(dBm) : {tx}\n"
        f"  OLT Rx ONT optical power(dBm) : {olt}\n{rule}" + _AFTER
    )


@pytest.mark.parametrize(
    ("model", "firmware", "command"),
    [
        ("MA5800-X2", "V100R019C00", _OPTICAL),
        ("MA5608T", "V800R013C00", _OPTICAL),
    ],
)
def test_optical_is_read_in_the_interface_and_the_context_is_left(
    model: str, firmware: str, command: str
) -> None:
    plugin, device, _ = build({command: command + _levels("-16.36", "2.30", "-")})
    config = {**CONFIG, "model": model, "firmware": firmware}
    seen = ask(plugin, ONT, _ONLY_OPTICAL, config=config).observation["optical"]
    assert seen["value"]["rx_dbm"] == -16.36
    assert seen["value"]["olt_rx_dbm"] == "not_readable"
    assert seen["value"]["temperature_c"] == "not_readable"
    lines = [line.strip() for line in device.channels[0].sent]
    start = lines.index("config")
    assert lines[start : start + 5] == [
        "config", "interface gpon 0/2", command, "quit", "quit",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("reply_text", "status"),
    [
        (f"{_OPTICAL}\n            ^\n  {_REJECTED}{_AFTER}", "malformed"),
        (f"{_collapsed(_OPTICAL)}\n  {_REJECTED}{_AFTER}", "rejected"),
        (f"{_OPTICAL}\n  Failure: The ONT does not exist{_AFTER}", "absent"),
        (f"{_OPTICAL}\n  Failure: Something else{_AFTER}", "malformed"),
        (_OPTICAL + _levels("-", "-", "-"), "malformed"),
    ],
)
def test_a_rejection_is_never_an_empty_success_and_leaves_the_context(
    reply_text: str, status: str
) -> None:
    plugin, device, _ = build({_OPTICAL: reply_text})
    result = ask(plugin, ONT, _ONLY_OPTICAL)
    assert result.status is not QueryStatus.SUCCEEDED and result.observation is None
    assert (result.status is QueryStatus.NOT_FOUND) is (status == "absent")
    lines = [line.strip() for line in device.channels[0].sent]
    assert lines[lines.index(_OPTICAL) + 1 :][:3] == ["quit", "quit", "quit"]


def test_an_echo_with_its_spaces_collapsed_is_recognised() -> None:
    plugin, _, _ = build(
        {_OPTICAL: _collapsed(_OPTICAL) + _levels("-16.36", "2.30", "-21.46")}
    )
    assert ask(plugin, ONT, _ONLY_OPTICAL).status is QueryStatus.SUCCEEDED


def test_no_answer_inside_the_interface_closes_the_session_and_types_nothing() -> None:
    plugin, device, backend = build({_OPTICAL: _OPTICAL + "\n  Rx optical"})
    result = ask(plugin, ONT, _ONLY_OPTICAL)
    assert result.status is not QueryStatus.SUCCEEDED
    assert device.channels[0].sent[-1].strip() == _OPTICAL
    assert device.closed == 1 and backend.held_exclusive() == set()


@pytest.mark.parametrize(
    "command", ["undo interface gpon 0/2", "display ont optical-info 1 0; reboot"]
)
def test_only_a_listed_read_is_ever_typed_inside_configuration(command: str) -> None:
    profile = builtin_registry().resolve("huawei", "MA5800-X2", "V100R019C00")
    clock = FakeClock()
    channel = ReplayChannel(clock, modes=dict(MODES))
    session = CliSession.attach(channel, profile, clock=clock)
    session.prepare()
    before = list(channel.sent)
    out = session.run_read("ont_optical", command, context="interface gpon 0/2")
    assert isinstance(out, Unreadable) and channel.sent == before


_MODELS = [("MA5800-X2", "V100R019C00"), ("MA5608T", "V800R013C00")]
_GONE = "  Failure: The ONT does not exist"


@pytest.mark.parametrize(("model", "firmware"), _MODELS)
@pytest.mark.parametrize(
    "echo",
    [_collapsed(_OPTICAL), "display ont optical-info 10"],  # all spaces, or one
)
def test_a_collapsed_and_rejected_command_in_the_interface_is_unreadable(
    model: str, firmware: str, echo: str
) -> None:
    plugin, _, _ = build({_OPTICAL: f"{echo}\n  {_REJECTED}{_AFTER}"})
    config = {**CONFIG, "model": model, "firmware": firmware}
    result = ask(plugin, ONT, _ONLY_OPTICAL, config=config)
    assert result.status not in (QueryStatus.SUCCEEDED, QueryStatus.NOT_FOUND)
    assert result.observation is None


@pytest.mark.parametrize(("model", "firmware"), _MODELS)
@pytest.mark.parametrize("part", ["detail", "optical", "service_ports"])
def test_an_absent_ont_is_not_there_on_every_part(
    model: str, firmware: str, part: str
) -> None:
    # Only the optical read runs inside the interface and ends at its prompt.
    end = _AFTER if part == "optical" else "\n\nlab-olt#"
    plugin, _, _ = build({"display": "{command}\n" + _GONE + end})
    config = {**CONFIG, "model": model, "firmware": firmware}
    result = ask(plugin, ONT, {"ont": "0/2/1 0", "parts": [part]}, config=config)
    assert result.status is QueryStatus.NOT_FOUND and result.observation is None


def test_optical_values_left_blank_are_not_a_reading() -> None:
    plugin, _, _ = build({_OPTICAL: _OPTICAL + _levels("", "", "")})
    result = ask(plugin, ONT, _ONLY_OPTICAL)
    assert result.status is QueryStatus.MALFORMED_PROVIDER_RESPONSE
    assert result.observation is None


def test_what_is_not_offered_is_refused_and_never_answered_empty() -> None:
    """No Ethernet port read exists, and no MA5600 profile."""
    plugin, device, _ = build({})
    result = ask(plugin, ONT, {"ont": "0/2/1 0", "parts": ["eth_ports"]})
    assert result.status is QueryStatus.INVALID_QUERY and result.observation is None
    config = {**CONFIG, "model": "MA5600", "firmware": "V800R013C00"}
    result = ask(plugin, ONT, _ONLY_OPTICAL, config=config)
    assert result.status is not QueryStatus.SUCCEEDED and result.observation is None
    assert not device.logins
