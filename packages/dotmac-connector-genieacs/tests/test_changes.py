"""Every change: what is sent, what is not, and what the engine does next."""

from __future__ import annotations

import hashlib
import logging
import threading
import time

import httpx
import pytest
from acs_support import (
    CHANNEL,
    CONFIG,
    IMAGE,
    KEY,
    MAPPING,
    SSID,
    VERSION,
    FakeAcs,
    apply_request,
    cancel_request,
    observe_request,
    typed,
)
from dotmac_connector_genieacs import DEVICE_CHANGE_CAPABILITY, GenieAcsPlugin
from dotmac_connector_genieacs.operations import Refused, one_change
from dotmac_integration.provisioning import _step_settlement
from dotmac_integration.spi import ProvisionResultStatus as S


def change(plugin: GenieAcsPlugin):
    # One handler serves every change capability.
    return plugin.provisioning_handler_for(DEVICE_CHANGE_CAPABILITY)


def set_ssid(value: str = "new-net", expect: str = "old-net", **extra: object):
    return apply_request(
        "parameters.set",
        {"device": "unit-1", "expect": {SSID: expect}, "set": {SSID: typed(value)}},
        **extra,  # type: ignore[arg-type]
    )


def add_mapping(instances: tuple[int, ...] = (1,)):
    return apply_request(
        "object.add",
        {"device": "unit-1", "object": MAPPING, "expect_instances": list(instances)},
    )


def restart(operation: str = "device.reboot", marker: str | None = "t0"):
    body = {"device": "unit-1", "expect_marker": marker}
    if operation == "device.factory_reset":
        body["probe"] = VERSION
    return apply_request(operation, body)


def upgrade(**change_: object):
    return apply_request(
        "firmware.download",
        {
            "device": "unit-1",
            "file_name": "v2",
            "sha256": hashlib.sha256(IMAGE).hexdigest(),
            "version_path": VERSION,
            "expect_version": "v1",
            "wish_version": "v2",
            "observe_every_seconds": 60,
            **change_,
        },
    )


def next_action(result) -> str:
    """What the engine does after an ``apply`` with this result."""
    return _step_settlement("apply", result)[1]


# -- the plain path ----------------------------------------------------------


def test_value_is_set_and_read_back(acs: FakeAcs, plugin: GenieAcsPlugin) -> None:
    done = change(plugin).apply(set_ssid())
    assert done.status is S.SUCCEEDED
    assert done.evidence["changed"] is True
    assert acs.real[SSID][0] == "new-net"
    assert len(acs.sent) == 1


def test_wished_state_already_there_sends_nothing(acs, plugin) -> None:
    done = change(plugin).apply(set_ssid("old-net", "old-net"))
    assert done.status is S.SUCCEEDED and acs.sent == []


def test_device_not_as_expected_sends_nothing(acs, plugin) -> None:
    acs.real[SSID][0] = "changed-by-hand"
    refused = change(plugin).apply(set_ssid())
    assert (refused.status, refused.error_code) == (S.TERMINAL, "state_differs")
    assert acs.sent == []


@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("InternetGatewayDevice.LAN.1.WLAN.1.Nope", "parameter_unknown"),
        (VERSION, "parameter_read_only"),
    ],
)
def test_unknown_or_read_only_parameter_is_not_sent(acs, plugin, path, code) -> None:
    body = {"device": "unit-1", "expect": {}, "set": {path: typed("x")}}
    refused = change(plugin).apply(apply_request("parameters.set", body))
    assert (refused.status, refused.error_code) == (S.TERMINAL, code)
    assert acs.sent == []


# -- device offline ----------------------------------------------------------


def test_device_off_gives_waiting_then_done(acs, plugin) -> None:
    acs.online = False
    sent = set_ssid()
    waiting = change(plugin).apply(sent)
    assert waiting.status is S.PENDING and waiting.provider_operation_ref
    assert next_action(waiting) == "observe"
    # Only the change waits; the reads that could not run are withdrawn.
    assert [t["name"] for t in acs.tasks.values()] == ["setParameterValues"]
    ref = waiting.provider_operation_ref
    assert change(plugin).observe(observe_request(sent, ref)).status is S.PENDING
    acs.come_online()
    assert change(plugin).observe(observe_request(sent, ref)).status is S.SUCCEEDED
    assert len(acs.sent) == 1


# -- lost answer, slow device ------------------------------------------------


@pytest.mark.parametrize("switch", ["lose", "slow"])
@pytest.mark.parametrize("online", [True, False])
def test_answer_not_received_is_read_and_never_resent(
    acs, plugin, switch, online
) -> None:
    acs.online = online
    setattr(acs, switch, "setParameterValues")
    sent = set_ssid()
    unknown = change(plugin).apply(sent)
    assert unknown.status is S.AMBIGUOUS
    assert next_action(unknown) == "observe"
    setattr(acs, switch, None)
    seen = change(plugin).observe(observe_request(sent))
    assert seen.status is (S.SUCCEEDED if online else S.PENDING)
    assert len(acs.sent) == 1


def test_lost_request_that_never_applied_ends_as_not_applied(acs, plugin) -> None:
    sent = set_ssid()
    seen = change(plugin).observe(observe_request(sent))
    assert (seen.status, seen.error_code) == (S.NOT_FOUND, "not_applied")
    assert acs.sent == []


@pytest.mark.parametrize(
    ("request_", "task"),
    [
        (restart(), "reboot"),
        (restart("device.factory_reset"), "factoryReset"),
        (upgrade(), "download"),
        (add_mapping(), "addObject"),
    ],
)
def test_never_repeated_by_itself(acs, plugin, request_, task) -> None:
    acs.lose = task
    unknown = change(plugin).apply(request_)
    assert unknown.status is S.AMBIGUOUS
    assert next_action(unknown) == "observe"
    acs.lose = None
    for _ in range(3):
        change(plugin).observe(observe_request(request_))
    assert [t["name"] for t in acs.sent] == [task]


def test_a_retried_reboot_order_does_not_reboot_twice(acs, plugin) -> None:
    sent = restart()
    accepted = change(plugin).apply(sent)
    assert accepted.status is S.PENDING
    observed = change(plugin).observe(
        observe_request(sent, accepted.provider_operation_ref)
    )
    assert observed.status is S.SUCCEEDED
    again = change(plugin).apply(restart())
    assert again.error_code == "state_differs"
    assert len(acs.sent) == 1


def test_reboot_not_yet_seen_stays_unknown(acs, plugin) -> None:
    acs.boot_on_reboot = False
    sent = restart()
    change(plugin).apply(sent)
    seen = change(plugin).observe(observe_request(sent))
    assert (seen.status, seen.error_code) == (S.AMBIGUOUS, "restart_not_seen")


# -- wrong login, server unreachable, address range ---------------------------


def test_wrong_login_is_not_sent(acs, plugin) -> None:
    acs.login = ("operator", "right")
    config = {**CONFIG, "username": "operator"}
    refused = change(plugin).apply(
        set_ssid(config=config, secrets={"acs_password": "wrong"})
    )
    assert (refused.status, refused.error_code) == (S.RETRYABLE, "login_refused")
    assert next_action(refused) == "apply"
    assert acs.sent == []
    done = change(plugin).apply(
        set_ssid(config=config, secrets={"acs_password": "right"})
    )
    assert done.status is S.SUCCEEDED


def test_server_unreachable_is_not_sent(acs, plugin) -> None:
    acs.down = True
    refused = change(plugin).apply(set_ssid())
    assert (refused.status, refused.error_code) == (S.RETRYABLE, "acs_unreachable")


@pytest.mark.parametrize(
    "overrides",
    [
        {"address": "198.51.100.7"},
        {"port": 80},
        {"_network_targets": []},
        {
            "address": "127.0.0.1",
            "_network_targets": [
                {
                    "cidr": "127.0.0.0/8",
                    "protocol": "tcp",
                    "first_port": 7557,
                    "last_port": 7557,
                }
            ],
        },
        {
            "address": "169.254.169.254",
            "_network_targets": [
                {
                    "cidr": "169.254.0.0/16",
                    "protocol": "tcp",
                    "first_port": 7557,
                    "last_port": 7557,
                }
            ],
        },
    ],
)
def test_address_outside_range_or_forbidden_has_no_traffic(
    acs, plugin, overrides
) -> None:
    refused = change(plugin).apply(set_ssid(config={**CONFIG, **overrides}))
    assert (refused.status, refused.error_code) == (S.RETRYABLE, "target_refused")
    assert acs.requests == []


# -- partial result and device faults -----------------------------------------


def test_partial_result_is_not_done(acs, plugin) -> None:
    acs.only = {SSID}
    body = {
        "device": "unit-1",
        "expect": {},
        "set": {SSID: typed("new-net"), CHANNEL: typed(6, "xsd:unsignedInt")},
    }
    result = change(plugin).apply(apply_request("parameters.set", body))
    assert (result.status, result.error_code) == (S.AMBIGUOUS, "read_back_differs")


@pytest.mark.parametrize("task", ["setParameterValues", "addObject"])
def test_device_fault_is_withdrawn_so_the_server_cannot_resend(
    acs, plugin, task
) -> None:
    acs.fault = task
    request_ = set_ssid() if task == "setParameterValues" else add_mapping()
    refused = change(plugin).apply(request_)
    assert (refused.status, refused.error_code) == (S.TERMINAL, "device_fault")
    assert acs.tasks == {} and acs.faults == {}


# -- repeated orders, two at once ----------------------------------------------


def test_repeated_order_finds_its_own_waiting_task(acs, plugin) -> None:
    acs.online = False
    first = change(plugin).apply(set_ssid())
    second = change(plugin).apply(set_ssid())
    assert second.status is S.PENDING
    assert second.provider_operation_ref == first.provider_operation_ref
    assert len(acs.sent) == 1


def test_repeated_add_does_not_add_a_second_object(acs, plugin) -> None:
    done = change(plugin).apply(add_mapping())
    assert done.status is S.SUCCEEDED and done.evidence["instance"] == 2
    again = change(plugin).apply(add_mapping())
    assert again.error_code == "state_differs"
    assert len(acs.sent) == 1


def test_different_order_behind_a_waiting_one_is_not_sent(acs, plugin) -> None:
    acs.online = False
    change(plugin).apply(set_ssid())
    busy = change(plugin).apply(set_ssid("other-net"))
    assert (busy.status, busy.error_code) == (S.RETRYABLE, "device_busy")
    assert len(acs.sent) == 1


def test_two_orders_at_once_send_one(acs, plugin) -> None:
    inside, release = threading.Event(), threading.Event()
    execute = acs.execute

    def held(task):
        if task["name"] == "setParameterValues":
            inside.set()
            assert release.wait(5)
        execute(task)

    acs.execute = held  # type: ignore[method-assign]
    results = []
    first = threading.Thread(
        target=lambda: results.append(change(plugin).apply(set_ssid()))
    )
    first.start()
    assert inside.wait(5)
    second = change(plugin).apply(set_ssid("other-net"))
    release.set()
    first.join(5)
    assert second.error_code == "device_busy" and second.status is S.RETRYABLE
    assert results[0].status is S.SUCCEEDED
    assert len(acs.sent) == 1


def test_the_per_device_guard_is_released() -> None:
    with one_change("server", "unit-1"):
        with pytest.raises(Refused), one_change("server", "unit-1"):
            pass
    with one_change("server", "unit-1"):
        pass


# -- objects, reset, firmware ----------------------------------------------


def test_object_removed_only_when_it_is_the_expected_one(acs, plugin) -> None:
    body = {
        "device": "unit-1",
        "object": f"{MAPPING}.1",
        "expect": {f"{MAPPING}.1.Name": "someone-else"},
    }
    refused = change(plugin).apply(apply_request("object.remove", body))
    assert refused.error_code == "state_differs" and acs.sent == []
    body["expect"] = {f"{MAPPING}.1.Name": "first"}
    request_ = apply_request("object.remove", body)
    assert change(plugin).apply(request_).status is S.SUCCEEDED
    again = change(plugin).apply(request_)
    assert again.status is S.SUCCEEDED and again.evidence["changed"] is False
    assert len(acs.sent) == 1


def test_reset_and_firmware_are_done_only_once_read_back(acs, plugin) -> None:
    for request_ in (restart("device.factory_reset"), upgrade()):
        accepted = change(plugin).apply(request_)
        assert accepted.status is S.PENDING
        done = change(plugin).observe(
            observe_request(request_, accepted.provider_operation_ref)
        )
        assert done.status is S.SUCCEEDED


# -- secrets ----------------------------------------------------------------


def set_key(secrets: dict[str, object]):
    return apply_request(
        "parameters.set",
        {
            "device": "unit-1",
            "expect": {},
            "set_by_ref": [
                {"path": KEY, "secret_ref": "wifi_key", "type": "xsd:string"}
            ],
        },
        secrets=secrets,
    )


def test_a_secret_is_accepted_but_never_called_checked(acs, plugin, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    missing = change(plugin).apply(set_key({}))
    assert (missing.status, missing.error_code) == (S.RETRYABLE, "secret_missing")
    sent = set_key({"wifi_key": "invented-secret"})
    done = change(plugin).apply(sent)
    assert done.status is S.SUCCEEDED
    assert done.error_code == "accepted_value_not_checkable"
    assert acs.real[KEY][0] == "invented-secret" and acs.delivered == [KEY]
    for text in (repr(dict(done.evidence)), repr(sent.step.input), caplog.text):
        assert "invented-secret" not in text


def test_a_secret_is_not_queued_for_a_device_that_does_not_answer(acs, plugin) -> None:
    acs.cache[KEY][0] = "invented-secret"  # the server still holds the old one
    acs.online = False
    out = change(plugin).apply(set_key({"wifi_key": "invented-secret"}))
    assert (out.status, out.error_code) == (S.RETRYABLE, "device_not_answering")
    assert acs.sent == [] and acs.tasks == {}


@pytest.mark.parametrize("stored", ["", "invented-secret"])
def test_a_lost_answer_for_a_secret_cannot_be_told(acs, plugin, stored) -> None:
    sent = set_key({"wifi_key": "invented-secret"})
    acs.lose = "setParameterValues"
    assert change(plugin).apply(sent).status is S.AMBIGUOUS
    acs.cache[KEY][0] = stored  # a stored copy is no proof either way
    seen = change(plugin).observe(observe_request(sent))
    assert (seen.status, seen.error_code) == (S.NOT_FOUND, "cannot_tell")


def test_a_password_never_goes_in_clear(acs, plugin) -> None:
    for name in ("KeyPassphrase", "WEPKey", "SAEPassphrase", "SharedSecret",
                 "password"):  # fmt: skip
        body = {"device": "unit-1", "expect": {}, "set": {f"A.{name}": typed("x")}}
        out = change(plugin).apply(apply_request("parameters.set", body))
        assert out.error_code == "secret_in_clear", name
    hidden = {"device": "unit-1", "expect": {KEY: "x"}, "set": {SSID: typed("n")}}
    config = {**CONFIG, "hidden_parameter_suffixes": []}
    out = change(plugin).apply(apply_request("parameters.set", hidden, config=config))
    assert out.error_code == "secret_in_clear"  # the setting only adds names
    assert acs.requests == []


# -- faults, expiry, limits ------------------------------------------------------


def test_a_lost_link_is_unknown_and_withdrawn(acs, plugin) -> None:
    acs.drop = "setParameterValues"
    out = change(plugin).apply(set_ssid())
    assert (out.status, out.error_code) == (S.AMBIGUOUS, "link_lost")
    assert acs.tasks == {} and acs.faults == {}


def test_a_refusal_that_cannot_be_withdrawn_is_not_final(acs, plugin) -> None:
    acs.fault, acs.busy = "setParameterValues", True
    out = change(plugin).apply(set_ssid())
    assert (out.status, out.error_code) == (S.AMBIGUOUS, "task_not_withdrawn")


@pytest.mark.parametrize("request_", [restart("device.factory_reset"), upgrade()])
def test_reset_and_firmware_never_wait(acs, plugin, request_) -> None:
    acs.online = False
    out = change(plugin).apply(request_)
    assert (out.status, out.error_code) == (S.RETRYABLE, "device_not_answering")
    assert acs.tasks == {} and acs.sent == []


def test_an_expired_task_blocks_nothing(acs, plugin) -> None:
    acs.online = False
    change(plugin).apply(set_ssid())
    for task in acs.tasks.values():
        task["expiry"] = "2000-01-01T00:00:00.000Z"
    newer = change(plugin).apply(set_ssid("other-net"))
    assert newer.status is S.PENDING and len(acs.tasks) == 1


def test_an_unclear_add_is_not_a_final_failure(acs, plugin) -> None:
    acs.execute = lambda task: None  # type: ignore[method-assign]
    out = change(plugin).apply(add_mapping())
    assert out.status is S.AMBIGUOUS and next_action(out) == "observe"


def test_true_and_one_are_one_value_for_booleans_only(acs, plugin) -> None:
    for store in (acs.real, acs.cache):
        store[SSID] = ["1", "xsd:string", True]
    body = {"device": "unit-1", "expect": {}, "set": {SSID: typed("true")}}
    out = change(plugin).apply(apply_request("parameters.set", body))
    assert out.evidence["changed"] is True and acs.real[SSID][0] == "true"


@pytest.mark.parametrize(
    ("limit", "code"),
    [
        ({"max_response_bytes": 1024}, "acs_response_too_large"),
        ({"operation_deadline_seconds": 1}, "acs_timeout"),
    ],
)
def test_time_and_size_are_bounded(acs, limit, code) -> None:
    handle = acs.handle

    def slow(request):
        if "operation_deadline_seconds" in limit:
            time.sleep(1.1)
        else:
            acs.real[SSID][0] = acs.cache[SSID][0] = "x" * 4096
        return handle(request)

    plugin = GenieAcsPlugin(transport=httpx.MockTransport(slow))
    out = change(plugin).apply(set_ssid(config={**CONFIG, **limit}))
    assert out.status is S.RETRYABLE and out.error_code == code, out.error_code
    assert acs.sent == []


def test_a_failed_download_is_withdrawn_so_it_is_not_repeated(acs, plugin) -> None:
    sent = upgrade()
    accepted = change(plugin).apply(sent)
    acs.real[VERSION][0] = "v1"
    acs.add_fault(
        "unit-1",
        accepted.provider_operation_ref,
        "cwmp.9010",
        {"name": "download", "fileType": "1 Firmware Upgrade Image", "fileName": "v2"},
    )
    seen = change(plugin).observe(observe_request(sent))  # the number was lost
    assert (seen.status, seen.error_code) == (S.TERMINAL, "device_fault")
    assert acs.faults == {}


@pytest.mark.parametrize(
    ("record", "change_", "code"),
    [
        (None, {}, "file_unknown"),
        ({"fileType": "3 Vendor Configuration File"}, {}, "file_mismatch"),
        ({"productClass": "other"}, {}, "file_mismatch"),
        ({"oui": "111111"}, {}, "file_mismatch"),
        ({"version": "v3"}, {}, "file_mismatch"),
        ({}, {"sha256": "0" * 64}, "file_checksum"),
    ],
)
def test_only_the_known_matching_file(acs, plugin, record, change_, code) -> None:
    if record is None:
        acs.files.clear()
    else:
        acs.files["v2"].update(record)
    out = change(plugin).apply(upgrade(**change_))
    assert (out.status, out.error_code) == (S.TERMINAL, code) and acs.sent == []


@pytest.mark.parametrize("name", ["*", "/.*/", "unit-*"])
def test_a_pattern_is_not_a_device(acs, plugin, name) -> None:
    body = {"device": name, "expect_marker": None}
    out = change(plugin).apply(apply_request("device.reboot", body))
    assert out.status is S.TERMINAL and acs.requests == []


def test_another_device_in_the_answer_is_refused(acs, plugin) -> None:
    body = {"device": "serial-1", "expect_marker": "t0"}  # answers as unit-1
    out = change(plugin).apply(apply_request("device.reboot", body))
    assert out.error_code == "device_ambiguous" and acs.sent == []


@pytest.mark.parametrize(("stale", "status"), [(1, S.SUCCEEDED), (99, S.RETRYABLE)])
def test_a_read_that_did_not_reach_the_device_is_not_a_confirmation(
    acs, plugin, stale, status
) -> None:
    acs.stale = stale  # seen on the real server, inside an older session
    out = change(plugin).apply(set_ssid("old-net", "old-net"))
    assert out.status is status, out.error_code
    assert acs.sent == []


# -- cancel -------------------------------------------------------------------


def test_cancel_withdraws_only_a_waiting_change(acs, plugin) -> None:
    acs.online = False
    sent = set_ssid()
    waiting = change(plugin).apply(sent)
    ref = waiting.provider_operation_ref
    assert change(plugin).cancel(cancel_request(sent, ref)).status is S.CANCELLED
    assert acs.tasks == {}
    # The device has not connected since: it certainly never ran.
    assert change(plugin).cancel(cancel_request(sent, ref)).status is S.CANCELLED
    acs.last_inform = "2030-01-01T00:00:02.000Z"
    seen = change(plugin).cancel(cancel_request(sent, ref))
    assert (seen.status, seen.error_code) == (S.AMBIGUOUS, "too_late")


@pytest.mark.parametrize(
    "body",
    [
        {"device": "unit-1", "expect": {}, "set": {}},
        {"device": "unit-1", "expect": {}, "set": {"a b": typed("x")}},
        {"device": "unit-1", "expect": {}, "set": {SSID: {"value": "x"}}},
        {"device": "unit-1", "set": {SSID: typed("x")}},
        {"device": "", "expect": {}, "set": {SSID: typed("x")}},
    ],
)
def test_invalid_step_is_refused(acs, plugin, body) -> None:
    refused = change(plugin).apply(apply_request("parameters.set", body))
    assert refused.status is S.TERMINAL and acs.sent == []


def test_there_is_no_free_operation(acs, plugin) -> None:
    refused = change(plugin).apply(apply_request("task.send", {"name": "reboot"}))
    assert (refused.status, refused.error_code) == (S.TERMINAL, "invalid_step")


# -- an order the server holds -------------------------------------------------


def set_key_order():
    body = {
        "device": "unit-1",
        "expect": {},
        "set_by_ref": [{"path": KEY, "secret_ref": "k", "type": "xsd:string"}],
    }
    return apply_request("parameters.set", body, secrets={"k": "invented-held"})


@pytest.mark.parametrize(
    "request_", [restart("device.factory_reset"), upgrade(), set_key_order()]
)
def test_an_order_the_server_holds_is_waiting_never_not_sent(acs, plugin, request_):
    acs.late = True
    out = change(plugin).apply(request_)
    assert (out.status, out.error_code) == (S.PENDING, "waiting_for_device")
    assert len(acs.tasks) == 1 and len(acs.sent) == 1
    assert next_action(out) == "observe"


@pytest.mark.parametrize(
    ("last_inform", "status", "code"),
    [
        ("2029-12-31T23:59:00.000Z", S.CANCELLED, None),
        ("2030-01-01T00:00:02.000Z", S.AMBIGUOUS, "withdrawn_too_late"),
    ],
)
def test_a_withdrawal_says_whether_it_was_in_time(
    acs, plugin, last_inform, status, code
) -> None:
    acs.late, acs.last_inform = True, last_inform
    sent = restart("device.factory_reset")
    ref = change(plugin).apply(sent).provider_operation_ref
    out = change(plugin).cancel(cancel_request(sent, ref))
    assert (out.status, out.error_code) == (status, code)


def test_an_expired_order_that_never_ran_is_said_to_be_not_run(acs, plugin) -> None:
    acs.late, acs.last_inform = True, "2029-12-31T23:59:00.000Z"
    sent = upgrade()
    ref = change(plugin).apply(sent).provider_operation_ref
    acs.tasks.clear()  # expired at the server
    out = change(plugin).observe(observe_request(sent, ref))
    assert (out.status, out.error_code) == (S.TERMINAL, "expired_not_run")


@pytest.mark.parametrize(
    ("adds", "status", "code"),
    [
        (True, S.SUCCEEDED, "added_with_fault"),
        (False, S.TERMINAL, "device_fault"),
    ],
)
def test_an_added_object_is_never_reported_as_refused(
    acs, plugin, adds, status, code
) -> None:
    acs.fault = "addObject"
    if adds:
        acs.add_then_fault = True
    out = change(plugin).apply(add_mapping())
    assert (out.status, out.error_code) == (status, code)
    assert acs.faults == {} and acs.tasks == {}
