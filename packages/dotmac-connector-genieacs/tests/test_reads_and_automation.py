"""The reads, the generated script and preset, and the plugin's declarations."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
from acs_support import (
    CONFIG,
    KEY,
    SSID,
    FakeAcs,
    apply_request,
    observe_request,
    query,
    typed,
)
from dotmac_connector_genieacs import (
    AUTOMATION_CHANGE_CAPABILITY,
    AUTOMATION_READ_CAPABILITY,
    FAULT_CAPABILITY,
    FIND_CAPABILITY,
    MANIFEST,
    PARAMETER_CAPABILITY,
    TASK_CAPABILITY,
    GenieAcsPlugin,
)
from dotmac_connector_genieacs.scripts import SettingsInvalid, is_generated, render
from dotmac_integration.conformance import assert_plugin_conforms
from dotmac_integration.spi import ConnectorMode, QueryStatus
from dotmac_integration.spi import ProvisionResultStatus as S

SETTINGS = {
    "name": "auto-inform",
    "events": ["2 PERIODIC"],
    "match": {"product_class": "model-1", "oui": "000000"},
    "values": {
        "InternetGatewayDevice.ManagementServer.PeriodicInformInterval": typed(
            300, "xsd:unsignedInt"
        ),
    },
}


def read(plugin: GenieAcsPlugin, capability: str, payload: dict, **extra):
    return plugin.request_handler_for(capability).query(
        query(capability, payload, **extra)
    )


def test_plugin_conforms_and_reads_are_apart_from_changes() -> None:
    assert_plugin_conforms(GenieAcsPlugin())
    for capability in MANIFEST.capabilities:
        assert capability.modes in (
            frozenset({ConnectorMode.REQUEST}),
            frozenset({ConnectorMode.PROVISION}),
        )


def test_find_parameters_preview_tasks_and_faults(acs: FakeAcs, plugin) -> None:
    found = read(plugin, FIND_CAPABILITY, {"serial_number": "serial-1"})
    assert [d["device"] for d in found.observation["devices"]] == ["unit-1"]
    seen = read(
        plugin,
        PARAMETER_CAPABILITY,
        {"device": "unit-1", "paths": [KEY, "No.Such"], "wished": {SSID: typed("n")}},
    ).observation
    assert seen["values"][SSID]["value"] == "old-net"
    assert list(seen["hidden"]) == [KEY]
    assert list(seen["missing"]) == ["No.Such"]
    assert seen["changes"][0]["differs"] is True
    assert acs.sent == []
    hidden = read(
        plugin,
        PARAMETER_CAPABILITY,
        {"device": "unit-1", "paths": [KEY]},
        config={**CONFIG, "hidden_parameter_suffixes": [".SSID"]},
    ).observation
    assert list(hidden["hidden"]) == [KEY] and not hidden["values"]
    bad = read(
        plugin,
        PARAMETER_CAPABILITY,
        {"device": "unit-1", "wished": {SSID: "not-an-object"}},
    )
    assert bad.status is QueryStatus.INVALID_QUERY
    acs.online = False
    acs.fault = None
    plugin.provisioning_handler_for("acs.device.change.v1").apply(
        apply_request(
            "parameters.set",
            {"device": "unit-1", "expect": {}, "set": {SSID: typed("n")}},
        )
    )
    waiting = read(plugin, TASK_CAPABILITY, {"device": "unit-1"}).observation
    assert waiting["tasks"][0]["name"] == "setParameterValues"
    assert list(waiting["tasks"][0]["parameters"]) == [SSID]
    acs.faults["f"] = {
        "_id": "f",
        "device": "unit-1",
        "code": "9002",
        "message": "serial-1 failed",
    }
    faults = read(plugin, FAULT_CAPABILITY, {"device": "unit-1"}).observation
    assert faults["faults"][0]["code"] == "9002"
    assert "serial-1" not in repr(faults["faults"][0])


def test_a_cut_off_answer_is_never_no_devices(acs, plugin) -> None:
    acs.down = True
    down = read(plugin, FIND_CAPABILITY, {"serial_number": "serial-1"})
    assert down.status is QueryStatus.PROVIDER_UNAVAILABLE
    assert down.observation is None


def test_read_failures_are_closed_codes(acs, plugin) -> None:
    assert (
        read(plugin, PARAMETER_CAPABILITY, {"device": "nobody", "paths": [SSID]}).status
        is QueryStatus.NOT_FOUND
    )
    assert (
        read(plugin, FIND_CAPABILITY, {"query": "{}"}).status
        is QueryStatus.INVALID_QUERY
    )
    acs.login = ("operator", "right")
    denied = read(plugin, FIND_CAPABILITY, {"device": "unit-1"})
    assert denied.status is QueryStatus.UNAUTHORIZED_PROVIDER_SESSION
    outside = read(
        plugin,
        FIND_CAPABILITY,
        {"device": "unit-1"},
        config={**CONFIG, "address": "198.51.100.7"},
    )
    assert outside.status is QueryStatus.INVALID_QUERY


def test_script_is_generated_deterministically_and_escapes_values() -> None:
    wished = {**SETTINGS, "values": {"A.B": typed('quote"and\\slash')}}
    first, second = render(wished), render(wished)
    assert first == second and is_generated(first.script)
    assert '"quote\\"and\\\\slash"' in first.script
    assert not is_generated(first.script + "log('x');\n")
    assert not is_generated("log('hand made');\n")
    assert first.preset["precondition"] == (
        'DeviceID.OUI = "000000" AND DeviceID.ProductClass = "model-1"'
    )


@pytest.mark.parametrize(
    ("change_", "code"),
    [
        ({"match": {}}, "condition_missing"),
        ({"match": None}, "condition_missing"),
        ({"match": {"all_devices": True, "oui": "000000"}}, "condition_invalid"),
        ({"match": {"oui": 'x" OR "'}}, "condition_invalid"),
        ({"precondition": "true"}, "settings_invalid"),
        ({"events": ["0 BOOTSTRAP", "2 PERIODIC"]}, "settings_invalid"),
        (
            {"values": {"A.B": {"secret": "s", "type": "xsd:string"}}},
            "password_in_script",
        ),  # fmt: skip
    ],
)
def test_settings_that_are_refused(change_, code) -> None:
    with pytest.raises(SettingsInvalid, match=code):
        render({**SETTINGS, **change_})


def automation(
    operation: str = "automation.put",
    body: dict | None = None,
    state_: str = "missing",
    config: dict | None = None,
    **extra: object,
):
    if body is None:
        body = {
            "settings": SETTINGS,
            "expect_state": state_,
            "expect_devices": 1,
            **extra,
        }
    return apply_request(operation, body, config=config)


def changes(plugin: GenieAcsPlugin):
    return plugin.provisioning_handler_for(AUTOMATION_CHANGE_CAPABILITY)


def preview(plugin: GenieAcsPlugin) -> dict:
    return dict(
        read(plugin, AUTOMATION_READ_CAPABILITY, {"settings": SETTINGS}).observation
    )


def state(plugin: GenieAcsPlugin) -> str:
    return preview(plugin)["state"]


def test_hand_made_script_is_taken_only_by_name(acs, plugin) -> None:
    assert preview(plugin)["devices"] == 1
    acs.provisions["auto-inform"] = {"_id": "auto-inform", "script": "x();"}
    assert state(plugin) == "hand_made"
    unnamed = changes(plugin).apply(automation(state_="hand_made"))
    assert unnamed.error_code == "not_ours"
    named = automation(state_="hand_made", replace_hand_made="auto-inform")
    done = changes(plugin).apply(named)
    assert done.status is S.SUCCEEDED and done.evidence["replaced"] == "hand_made"
    assert done.evidence["device_service_checked"] is True
    assert state(plugin) == "current"
    again = changes(plugin).apply(named)
    assert again.evidence["changed"] is False


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"state_": "differs"}, "state_differs"),
        (
            {"config": {**CONFIG, "automation_device_limit": 0}},
            "confirmation_required",
        ),  # fmt: skip
        ({"config": {**CONFIG, "automation_prefix": "other-"}}, "not_ours"),
        (
            {"config": {k: v for k, v in CONFIG.items() if k != "automation_prefix"}},
            "automation_prefix_missing",
        ),  # fmt: skip
    ],
)
def test_an_automation_order_is_checked_first(acs, plugin, kwargs, code) -> None:
    out = changes(plugin).apply(automation(**kwargs))
    assert (out.status, out.error_code) == (S.TERMINAL, code)
    assert not acs.provisions and not acs.presets


def test_a_write_after_which_no_device_is_served_is_put_back(acs, plugin) -> None:
    handle = acs.handle

    def fragile(request):
        answer = handle(request)
        if request.method == "PUT":
            acs.online = False
        if request.method == "DELETE" and "/presets/" in request.url.path:
            acs.online = True
        return answer

    broken = GenieAcsPlugin(transport=httpx.MockTransport(fragile))
    out = changes(broken).apply(automation())
    assert (out.status, out.error_code) == (S.TERMINAL, "device_service_failed")
    assert not acs.provisions and not acs.presets


def test_lost_put_is_read(acs, plugin) -> None:
    acs.lose = "PUT"
    sent = automation()
    out = changes(plugin).apply(sent)
    # The script landed and the preset was never sent: half, so put back.
    assert (out.status, out.error_code) == (S.TERMINAL, "half_written_restored")
    assert not acs.provisions and not acs.presets
    assert out.evidence["previous_version"] == "none"
    assert len(out.evidence["wished_version"]) == 12


def _on_put(acs, kind: str, then: Callable[[], None] | None = None):
    """The write of ``kind`` lands and its answer is lost."""
    handle = acs.handle
    lost: list[str] = []

    def flaky(request):
        answer = handle(request)
        if request.method == "PUT" and f"/{kind}/" in request.url.path and not lost:
            lost.append(kind)
            if then:
                then()
            raise httpx.ReadTimeout("lost", request=request)
        return answer

    return GenieAcsPlugin(transport=httpx.MockTransport(flaky))


def test_a_half_write_over_a_hand_made_script_brings_it_back(acs) -> None:
    old = {"_id": "auto-inform", "script": "x();"}
    acs.provisions["auto-inform"] = dict(old)
    sent = automation(state_="hand_made", replace_hand_made="auto-inform")
    out = changes(_on_put(acs, "provisions")).apply(sent)
    assert out.error_code == "half_written_restored"
    assert acs.provisions["auto-inform"]["script"] == "x();" and not acs.presets


def test_a_whole_version_after_a_lost_answer_is_left_and_named(acs, plugin) -> None:
    sent = automation()
    out = changes(_on_put(acs, "presets")).apply(sent)
    assert (out.status, out.error_code) == (S.AMBIGUOUS, "unknown")
    assert {"previous_version", "wished_version"} <= set(out.evidence)
    assert acs.provisions and acs.presets
    assert changes(plugin).observe(observe_request(sent)).status is S.SUCCEEDED


def test_another_hands_write_is_never_overwritten(acs, plugin) -> None:
    def other() -> None:
        acs.provisions["auto-inform"] = {"_id": "auto-inform", "script": "y();"}

    sent = automation()
    out = changes(_on_put(acs, "provisions", other)).apply(sent)
    assert (out.status, out.error_code) == (S.AMBIGUOUS, "unknown")
    assert acs.provisions["auto-inform"]["script"] == "y();"


@pytest.mark.parametrize(("every", "code"), [(None, "invalid_step"), (61, None)])
def test_a_firmware_order_states_how_often_it_is_observed(acs, plugin, every, code):
    body = {
        "device": "unit-1",
        "file_name": "v2",
        "sha256": "0" * 64,
        "version_path": "a.b",
        "expect_version": "v1",
        "wish_version": "v2",
    }
    if every is not None:
        body["observe_every_seconds"] = every
    handler = plugin.provisioning_handler_for("acs.device.firmware.v1")
    out = handler.apply(apply_request("firmware.download", body))
    assert (out.status, out.error_code) == (
        S.TERMINAL,
        code or "observe_interval_too_long",
    )
    assert not [r for r in acs.requests if r[0] == "POST"]


def test_only_a_generated_script_is_removed(acs, plugin) -> None:
    acs.provisions["auto-inform"] = {"_id": "auto-inform", "script": "x();"}
    remove = automation("automation.remove", {"name": "auto-inform"})
    assert changes(plugin).apply(remove).error_code == "not_generated"
    acs.provisions.clear()
    changes(plugin).apply(automation())
    assert changes(plugin).apply(remove).status is S.SUCCEEDED
    assert not acs.provisions and not acs.presets


def test_a_certificate_authority_that_cannot_be_read_is_refused() -> None:
    config = {**CONFIG, "tls": True, "ca_certificate": "not a certificate"}
    plugin = GenieAcsPlugin()
    out = read(plugin, FIND_CAPABILITY, {"device": "unit-1"}, config=config)
    assert out.status is QueryStatus.INVALID_QUERY


def test_validate_connection_names_codes_only() -> None:
    plugin = GenieAcsPlugin()
    good = {k: v for k, v in CONFIG.items() if k != "_network_targets"}
    assert plugin.validate_connection(config=good, secrets={})[0].ok
    for config, code in (
        ({**good, "extra": 1}, "config_invalid"),
        ({**good, "username": "u"}, "login_missing"),
        ({**good, "address": "198.18.0.1", "tls": False}, None),
        ({**good, "address": "8.8.8.8"}, "target_refused"),
    ):
        found = plugin.validate_connection(config=config, secrets={})[0]
        assert code is None or found.code == code
    said = plugin.validate_connection(config={**good, "tls": True}, secrets={})
    plain = {**good, "address": "192.0.2.30", "tls": False}
    warned = plugin.validate_connection(config=plain, secrets={})
    assert "plain_tcp_unencrypted" not in [d.code for d in said]
    assert [d.code for d in warned] == ["config_valid", "plain_tcp_unencrypted"]
