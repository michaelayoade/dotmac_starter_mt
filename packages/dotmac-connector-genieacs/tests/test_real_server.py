"""The same connector against a real GenieACS, MongoDB and simulated devices.

Started by ``acs/run.sh``, which sets ``ACS_TEST_URL``. The simulator is
``genieacs-sim`` (MIT) with a test patch: it listens for connection requests,
answers Reboot, FactoryReset and Download, never reads passwords back, restores
factory values on reset, and can lose the link after obeying an order. Skipped
without it.

The configured address is from the documentation range; ``Wire`` carries it to
the server under test and can lose an answer after the request has arrived.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Callable

import httpx
import pytest
from acs_support import (
    ADDRESS,
    CONFIG,
    apply_request,
    cancel_request,
    observe_request,
    query,
    typed,
)
from dotmac_connector_genieacs import GenieAcsPlugin
from dotmac_integration.spi import ProvisionResultStatus as S
from dotmac_integration.spi import QueryStatus

URL = os.environ.get("ACS_TEST_URL", "")
SIM = os.environ.get("ACS_TEST_SIM", "")
FS_PORT = os.environ.get("ACS_TEST_FS_PORT", "")
pytestmark = pytest.mark.skipif(not URL, reason="run acs/run.sh")

ROOT = "InternetGatewayDevice"
WLAN = f"{ROOT}.LANDevice.1.WLANConfiguration"
SSID = f"{WLAN}.1.SSID"
KEY = f"{WLAN}.1.PreSharedKey.1.PreSharedKey"
VERSION = f"{ROOT}.DeviceInfo.SoftwareVersion"
MAPPING = f"{ROOT}.WANDevice.1.WANConnectionDevice.1.WANIPConnection"
INTERVAL = f"{ROOT}.ManagementServer.PeriodicInformInterval"
IMAGE = b"invented image"

SETTINGS_CONFIG: dict[str, object] = {
    **CONFIG,
    "file_server_port": 7567,
    "automation_prefix": "auto-",
    "server_retry_delay_seconds": 5,  # as acs/run.sh sets the server
    "_network_targets": [
        {"cidr": "192.0.2.0/24", "protocol": "tcp", "first_port": p, "last_port": p}
        for p in (7557, 7567)
    ],
}


class Wire(httpx.BaseTransport):
    def __init__(self) -> None:
        self.inner = httpx.HTTPTransport()
        self.lose: str | None = None
        self.lose_put: str | None = None  # "provisions" or "presets", once
        self.mute: str | None = None  # the device ignores the call for this task
        self.posts: list[bytes] = []
        self.spoil: Callable[[], None] | None = None

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        target = httpx.URL(URL)
        port = int(FS_PORT) if request.url.port == 7567 else target.port
        assert request.url.host == ADDRESS
        request.url = request.url.copy_with(host=target.host, port=port)
        muted = self.mute and request.method == "POST" and (
            f'"{self.mute}"'.encode() in request.read()
        )  # fmt: skip
        if muted:
            sim("/control?mute=1")
        response = self.inner.handle_request(request)
        if muted:
            response.read()
            sim("/control?mute=0")
        lost = self.lose_put
        if request.method == "PUT" and lost and f"/{lost}/" in request.url.path:
            response.read()
            self.lose_put = None
            raise httpx.ReadTimeout("lost", request=request)
        if request.method == "PUT" and "/presets/" in request.url.path and self.spoil:
            response.read()
            spoil, self.spoil = self.spoil, None
            spoil()
        if request.method == "POST":
            body = request.read()
            self.posts.append(body)
            if self.lose and self.lose.encode() in body:
                response.read()
                raise httpx.ReadError("cut", request=request)
        return response

    def sent(self, name: str) -> int:
        return sum(f'"name": "{name}"'.encode() in body for body in self.posts)


@pytest.fixture
def wire() -> Wire:
    return Wire()


@pytest.fixture
def plugin(wire: Wire) -> GenieAcsPlugin:  # type: ignore[override]
    sim("/control?reset=1")
    nbi_wipe()
    return GenieAcsPlugin(transport=wire)


def sim(path: str) -> dict[str, int]:
    answer = httpx.get(f"{SIM}{path}")
    return answer.json() if path == "/state" else {}


def arrived(order: str) -> int:
    return sim("/state").get(order, 0)


def device(number: str) -> str:
    return f"202BC1-BM632w-{number}"


ONLINE, OFFLINE = device("000000"), device("000001")


def nbi(path: str, **query_: object) -> list[dict]:
    params = {"query": json.dumps(query_)}
    return httpx.get(f"{URL}/{path}", params=params).json()


def nbi_wipe() -> None:
    """Nothing left over from the previous test: tasks, faults, presets."""
    for kind in ("tasks", "faults", "presets", "provisions"):
        for row in nbi(kind):
            if not row["_id"].startswith(("auto-", "hand")) and kind[0] == "p":
                continue
            httpx.delete(f"{URL}/{kind}/{row['_id']}")


def session(unit: str = ONLINE) -> None:
    """Make the device connect, as its next periodic report would."""
    httpx.post(
        f"{URL}/devices/{unit}/tasks?connection_request&timeout=10000",
        content=json.dumps({"name": "getParameterValues", "parameterNames": [VERSION]}),
        timeout=30,
    )


def read(plugin, unit: str, *paths: str, refresh: bool = True):
    return plugin.request_handler_for("acs.parameter.read.v1").query(
        query(
            "acs.parameter.read.v1",
            {"device": unit, "paths": list(paths), "refresh": refresh},
        )
    )


def value(plugin, unit: str, path: str) -> object:
    return read(plugin, unit, path).observation["values"][path]["value"]


def stored(plugin, unit: str, path: str) -> object:
    return read(plugin, unit, path, refresh=False).observation["values"][path]["value"]


def order(operation: str, body: dict, **extra: object):
    extra.setdefault("config", SETTINGS_CONFIG)
    capability = {
        "device.factory_reset": "acs.device.factory_reset.v1",
        "firmware.download": "acs.device.firmware.v1",
    }.get(operation)
    if capability:
        extra["capability"] = capability
    return apply_request(operation, body, **extra)  # type: ignore[arg-type]


def change(plugin, sent=None):
    capability = "acs.device.change.v1" if sent is None else sent.capability_id
    return plugin.provisioning_handler_for(capability)


def run(plugin, sent):
    return change(plugin, sent).apply(sent)


def look(plugin, sent, ref: str = ""):
    return change(plugin, sent).observe(observe_request(sent, ref))


def until(plugin, sent, ref: str, status: S, seconds: int = 90):
    deadline = time.monotonic() + seconds
    while True:
        seen = look(plugin, sent, ref)
        if seen.status is status or time.monotonic() > deadline:
            return seen
        time.sleep(2)


def set_ssid(plugin, unit: str, wished: str | None = None):
    # An online unit is read; an offline one only has what the server holds.
    current = (
        value(plugin, unit, SSID) if unit == ONLINE else stored(plugin, unit, SSID)
    )
    body = {
        "device": unit,
        "expect": {SSID: current},
        "set": {SSID: typed(current if wished is None else wished)},
    }
    return order("parameters.set", body)


def set_key(password: str, unit: str = ONLINE):
    body = {
        "device": unit,
        "expect": {},
        "set_by_ref": [{"path": KEY, "secret_ref": "k", "type": "xsd:string"}],
    }
    return order("parameters.set", body, secrets={"k": password})


def marker(plugin, unit: str, name: str) -> object:
    found = plugin.request_handler_for("acs.device.find.v1").query(
        query("acs.device.find.v1", {"device": unit})
    )
    return found.observation["devices"][0][name]


def restart(plugin, operation: str, unit: str = ONLINE):
    reset = operation == "device.factory_reset"
    known = marker(plugin, unit, "last_bootstrap" if reset else "last_boot")
    body = {"device": unit, "expect_marker": known}
    if reset:
        body["probe"] = VERSION
    return order(operation, body)


# -- 1: a lost link is unknown, and nothing is sent again ------------------------


def test_value_is_set_and_confirmed_by_the_device(plugin, wire) -> None:
    done = run(plugin, set_ssid(plugin, ONLINE, f"net-{time.time_ns()}"))
    assert (done.status, done.error_code) == (S.SUCCEEDED, None)
    assert done.evidence["confirmed_at"]
    assert wire.sent("setParameterValues") == 1


def test_link_lost_after_a_change_is_unknown_then_read(plugin, wire) -> None:
    sent = set_ssid(plugin, ONLINE, f"drop-{time.time_ns()}")
    before = arrived("SetParameterValues")
    sim("/control?drop=SetParameterValues")
    out = run(plugin, sent)
    assert (out.status, out.error_code) == (S.AMBIGUOUS, "link_lost")
    assert nbi("tasks", device=ONLINE) == [] == nbi("faults", device=ONLINE)
    time.sleep(7)  # past the server's retry wait
    session()
    assert arrived("SetParameterValues") == before + 1
    seen = look(plugin, sent, out.provider_operation_ref)
    assert (seen.status, seen.error_code) == (S.SUCCEEDED, None)


@pytest.mark.parametrize(
    ("operation", "rpc"),
    [("device.reboot", "Reboot"), ("device.factory_reset", "FactoryReset")],
)
def test_link_lost_after_a_restart_is_unknown(plugin, wire, operation, rpc) -> None:
    sent = restart(plugin, operation)
    before = arrived(rpc)
    sim(f"/control?drop={rpc}")
    out = run(plugin, sent)
    assert out.status in (S.AMBIGUOUS, S.PENDING), out.error_code
    time.sleep(7)
    session()
    assert look(plugin, sent, out.provider_operation_ref).status is not S.TERMINAL
    assert arrived(rpc) == before + 1
    assert nbi("tasks", device=ONLINE) == []


# -- 2 and 3: done only when the device itself confirms --------------------------


def test_a_password_is_accepted_but_not_checkable_and_always_sent(plugin, wire) -> None:
    password = f"invented-{time.time_ns()}"
    for turn in (1, 2):
        before = arrived("SetParameterValues")
        done = run(plugin, set_key(password))
        assert done.status is S.SUCCEEDED, done.error_code
        assert done.error_code == "accepted_value_not_checkable"
        assert arrived("SetParameterValues") == before + 1, turn
    sim("/control?reset=1")  # the unit loses it; the same order sends it again
    before = arrived("SetParameterValues")
    assert run(plugin, set_key(password)).status is S.SUCCEEDED
    assert arrived("SetParameterValues") == before + 1
    assert look(plugin, set_key(password)).status is S.NOT_FOUND


def test_a_password_never_waits_for_an_offline_device(plugin, wire) -> None:
    out = run(plugin, set_key("invented-offline", OFFLINE))
    assert (out.status, out.error_code) == (S.RETRYABLE, "device_not_answering")
    assert nbi("tasks", device=OFFLINE) == [] and not wire.sent("setParameterValues")


def test_the_stored_copy_of_an_offline_device_is_never_done(plugin, wire) -> None:
    out = run(plugin, set_ssid(plugin, OFFLINE))  # wished equals stored
    assert (out.status, out.error_code) == (S.RETRYABLE, "device_not_answering")
    assert not wire.sent("setParameterValues")


@pytest.mark.parametrize("operation", ["object.add", "object.remove"])
def test_objects_of_an_offline_device_are_not_touched(plugin, wire, operation) -> None:
    body = (
        {"device": OFFLINE, "object": MAPPING, "expect_instances": [1]}
        if operation == "object.add"
        else {
            "device": OFFLINE,
            "object": f"{MAPPING}.1",
            "expect": {f"{MAPPING}.1.Name": "x"},
        }
    )
    out = run(plugin, order(operation, body))
    assert (out.status, out.error_code) == (S.RETRYABLE, "device_not_answering")
    assert nbi("tasks", device=OFFLINE) == []


def test_waiting_change_for_an_offline_device_can_be_cancelled(plugin, wire) -> None:
    sent = set_ssid(plugin, OFFLINE, "offline-net")
    waiting = run(plugin, sent)
    assert waiting.status is S.PENDING
    assert waiting.evidence["compared_with"] == "stored"
    ref = waiting.provider_operation_ref
    assert run(plugin, sent).provider_operation_ref == ref
    assert wire.sent("setParameterValues") == 1
    assert change(plugin).cancel(cancel_request(sent, ref)).status is S.CANCELLED
    assert nbi("tasks", device=OFFLINE) == []


def test_a_lost_order_can_be_cancelled(plugin, wire) -> None:
    sent = set_ssid(plugin, OFFLINE, "lost-offline")
    wire.lose = "setParameterValues"
    out = run(plugin, sent)
    assert (out.status, out.provider_operation_ref) == (S.AMBIGUOUS, "lost")
    wire.lose = None
    assert change(plugin).cancel(cancel_request(sent, "lost")).status is S.CANCELLED
    assert nbi("tasks", device=OFFLINE) == []


def test_an_expired_task_does_not_block_a_newer_change(plugin, wire) -> None:
    httpx.post(
        f"{URL}/devices/{OFFLINE}/tasks",
        content=json.dumps({"name": "reboot", "expiry": 2}),
    )
    time.sleep(3)
    newer = run(plugin, set_ssid(plugin, OFFLINE, "newer-net"))
    assert newer.status is S.PENDING, newer.error_code
    assert [t["name"] for t in nbi("tasks", device=OFFLINE)] == ["setParameterValues"]


def test_object_added_and_removed(plugin, wire) -> None:
    add = order(
        "object.add", {"device": ONLINE, "object": MAPPING, "expect_instances": [1]}
    )
    done = run(plugin, add)
    assert (done.status, done.error_code) == (S.SUCCEEDED, None)
    instance = f"{MAPPING}.{done.evidence['instance']}"
    assert run(plugin, add).error_code == "state_differs"
    name = value(plugin, ONLINE, f"{instance}.Name")
    remove = order(
        "object.remove",
        {"device": ONLINE, "object": instance, "expect": {f"{instance}.Name": name}},
    )
    assert run(plugin, remove).status is S.SUCCEEDED
    assert wire.sent("addObject") == 1 and wire.sent("deleteObject") == 1


@pytest.mark.parametrize(
    ("operation", "rpc"),
    [("device.reboot", "Reboot"), ("device.factory_reset", "FactoryReset")],
)
def test_restart_is_never_repeated(plugin, wire, operation, rpc) -> None:
    sent = restart(plugin, operation)
    before = arrived(rpc)
    assert run(plugin, sent).status is S.PENDING
    assert until(plugin, sent, "", S.SUCCEEDED).status is S.SUCCEEDED
    assert run(plugin, sent).error_code == "state_differs"
    assert arrived(rpc) == before + 1


# -- 4: automation ---------------------------------------------------------------


def settings(**change_: object) -> dict[str, object]:
    return {
        "name": "auto-inform",
        "events": ["2 PERIODIC"],
        "match": {"product_class": "BM632w"},
        "values": {INTERVAL: typed(600, "xsd:unsignedInt")},
        **change_,
    }


def put(state: str, devices: int, settings_: dict | None = None, **extra: object):
    return order(
        "automation.put",
        {
            "settings": settings_ or settings(),
            "expect_state": state,
            "expect_devices": devices,
            **extra,
        },
    )


@pytest.mark.parametrize(
    "match",
    [None, {}, {"product_class": 'x" OR true OR "'}, {"tag": "not ( valid"}],
)
def test_a_condition_that_is_not_typed_is_refused(plugin, wire, match) -> None:
    out = run(plugin, put("missing", 2, settings(match=match)))
    assert out.status is S.TERMINAL
    assert out.error_code in ("condition_missing", "condition_invalid")
    assert nbi("presets", _id="auto-inform") == []


def preview(plugin, wished: dict) -> dict:
    out = plugin.request_handler_for("acs.automation.read.v1").query(
        query(
            "acs.automation.read.v1",
            {"settings": wished},
            config=SETTINGS_CONFIG,
        )
    )
    return dict(out.observation)


def test_the_hit_devices_are_counted_and_must_be_confirmed(plugin, wire) -> None:
    seen = preview(plugin, settings())
    assert (seen["devices"], seen["needs_confirmation"]) == (2, True)
    assert preview(plugin, settings(match={"tag": "nobody"}))["devices"] == 0
    assert run(plugin, put("missing", 1)).error_code == "device_count_differs"
    assert run(plugin, put("missing", 2)).error_code == "confirmation_required"
    assert nbi("presets", _id="auto-inform") == []
    done = run(plugin, put("missing", 2, confirmed_devices=2))
    assert done.status is S.SUCCEEDED, done.error_code
    assert done.evidence["device_service_checked"] is True
    session()  # the real program accepts the composed condition
    assert nbi("faults", device=ONLINE) == []
    assert value(plugin, ONLINE, INTERVAL) == 600
    remove = order("automation.remove", {"name": "auto-inform"})
    assert run(plugin, remove).status is S.SUCCEEDED


def test_a_hand_made_or_foreign_script_is_taken_only_by_name(plugin, wire) -> None:
    httpx.put(f"{URL}/provisions/hand", content=b"log('by hand');")
    wished = settings(name="hand")
    assert run(plugin, put("hand_made", 2, wished)).error_code == "not_ours"
    done = run(
        plugin,
        put("hand_made", 2, wished, confirmed_devices=2, replace_hand_made="hand"),
    )
    assert done.status is S.SUCCEEDED, done.error_code
    httpx.delete(f"{URL}/presets/hand")
    httpx.delete(f"{URL}/provisions/hand")


def test_a_write_that_stops_the_device_service_is_put_back(plugin, wire) -> None:
    def spoil() -> None:  # what a bad condition does to the real program
        httpx.put(
            f"{URL}/presets/auto-inform",
            content=json.dumps(
                {
                    "weight": 0,
                    "precondition": "not ( valid",
                    "configurations": [{"type": "provision", "name": "auto-inform"}],
                }
            ),
        )

    wire.spoil = spoil
    out = run(plugin, put("missing", 2, confirmed_devices=2))
    assert (out.status, out.error_code) == (S.TERMINAL, "device_service_failed")
    assert nbi("presets", _id="auto-inform") == []
    assert read(plugin, ONLINE, VERSION).observation["read_from"] == "device"


@pytest.mark.parametrize(
    ("kind", "status", "code"),
    [
        ("provisions", S.TERMINAL, "half_written_restored"),
        ("presets", S.AMBIGUOUS, "unknown"),
    ],
)
def test_a_lost_automation_answer_on_the_real_server(
    plugin, wire, kind: str, status, code: str
) -> None:
    wire.lose_put = kind
    out = run(plugin, put("missing", 2, confirmed_devices=2))
    assert (out.status, out.error_code) == (status, code)
    present = bool(nbi("provisions", _id="auto-inform"))
    assert present is (kind == "presets")
    assert bool(nbi("presets", _id="auto-inform")) is (kind == "presets")


def test_the_server_offers_no_task_setting_that_stops_its_repeats(wire) -> None:
    """Why a firmware order needs an observer: with no observer, one short-lived
    task whose download fails is downloaded again."""
    name = f"again-{time.time_ns()}.bin"
    upload(name, name)
    before = arrived("Download")
    sim("/control?download=fail")
    task = {
        "name": "download",
        "fileName": name,
        "fileType": "1 Firmware Upgrade Image",
        "expiry": 2,
    }
    httpx.post(
        f"{URL}/devices/{ONLINE}/tasks?connection_request&timeout=10000",
        content=json.dumps(task),
        timeout=30,
    )
    for _ in range(3):
        time.sleep(7)
        session()
    assert arrived("Download") > before + 1


# -- 5 and 6: firmware and factory reset -----------------------------------------


def upload(name: str, version: str, product: str = "BM632w") -> None:
    httpx.put(
        f"{URL}/files/{name}",
        content=IMAGE,
        headers={
            "fileType": "1 Firmware Upgrade Image",
            "oui": "202BC1",
            "productClass": product,
            "version": version,
        },
    ).raise_for_status()


def firmware(plugin, name: str, wished: str, unit: str = ONLINE, **change_):
    body = {
        "device": unit,
        "file_name": name,
        "sha256": hashlib.sha256(IMAGE).hexdigest(),
        "version_path": VERSION,
        "expect_version": (value if unit == ONLINE else stored)(plugin, unit, VERSION),
        "wish_version": wished,
        "observe_every_seconds": 1,
        **change_,
    }
    return order("firmware.download", body)


def test_firmware_download(plugin, wire) -> None:
    name = f"test-{time.time_ns()}.bin"
    upload(name, name)
    sent = firmware(plugin, name, name)
    accepted = run(plugin, sent)
    assert accepted.status is S.PENDING, accepted.error_code
    ref = accepted.provider_operation_ref
    assert until(plugin, sent, ref, S.SUCCEEDED).status is S.SUCCEEDED
    assert wire.sent("download") == 1


def test_one_order_is_one_download_when_it_fails(plugin, wire) -> None:
    name = f"fail-{time.time_ns()}.bin"
    upload(name, name)
    sent = firmware(plugin, name, name)
    before = arrived("Download")
    sim("/control?download=fail")
    out = run(plugin, sent)
    if out.status is not S.TERMINAL:
        out = until(plugin, sent, out.provider_operation_ref, S.TERMINAL, 20)
    assert (out.status, out.error_code) == (S.TERMINAL, "device_fault")
    for _ in range(3):
        time.sleep(7)
        session()
    assert arrived("Download") == before + 1
    assert nbi("faults", device=ONLINE) == []


@pytest.mark.parametrize(
    ("file", "change_", "code"),
    [
        ("absent.bin", {}, "file_unknown"),
        ("other-model.bin", {}, "file_mismatch"),
        ("good.bin", {"sha256": "0" * 64}, "file_checksum"),
    ],
)
def test_only_the_known_matching_file_is_ordered(
    plugin, wire, file, change_, code
) -> None:
    upload("good.bin", "v9")
    upload("other-model.bin", "v9", product="Other")
    out = run(plugin, firmware(plugin, file, "v9", **change_))
    assert (out.status, out.error_code) == (S.TERMINAL, code)
    assert not wire.sent("download")


@pytest.mark.parametrize("operation", ["device.factory_reset", "firmware.download"])
def test_reset_and_firmware_never_wait(plugin, wire, operation) -> None:
    upload("good.bin", "v9")
    sent = (
        restart(plugin, operation, OFFLINE)
        if operation == "device.factory_reset"
        else firmware(plugin, "good.bin", "v9", OFFLINE)
    )
    out = run(plugin, sent)
    assert (out.status, out.error_code) == (S.RETRYABLE, "device_not_answering")
    assert nbi("tasks", device=OFFLINE) == []


# -- an order the server holds -------------------------------------------------


@pytest.mark.parametrize("operation", ["device.factory_reset", "firmware.download"])
def test_an_order_the_server_holds_and_can_be_withdrawn_in_time(
    plugin, wire, operation: str
) -> None:
    upload("good.bin", "v9")
    sent = (
        restart(plugin, operation)
        if operation == "device.factory_reset"
        else firmware(plugin, "good.bin", "v9")
    )
    wire.mute = "factoryReset" if operation == "device.factory_reset" else "download"
    out = run(plugin, sent)
    assert (out.status, out.error_code) == (S.PENDING, "waiting_for_device")
    handler = plugin.provisioning_handler_for(sent.capability_id)
    gone = handler.cancel(cancel_request(sent, out.provider_operation_ref))
    assert gone.status is S.CANCELLED, gone.error_code
    assert nbi("tasks", device=ONLINE) == []


def test_an_order_a_late_device_took_is_too_late_to_withdraw(plugin, wire) -> None:
    sent = restart(plugin, "device.factory_reset")
    wire.mute = "factoryReset"
    before = arrived("FactoryReset")
    out = run(plugin, sent)
    assert out.status is S.PENDING
    session()  # the device comes, late
    handler = plugin.provisioning_handler_for(sent.capability_id)
    seen = handler.cancel(cancel_request(sent, out.provider_operation_ref))
    assert (seen.status, seen.error_code) == (S.AMBIGUOUS, "too_late")
    assert arrived("FactoryReset") == before + 1
    again = run(plugin, sent)  # the same order again sends nothing
    assert again.status is not S.PENDING and arrived("FactoryReset") == before + 1


def test_an_expired_order_is_said_to_be_not_run(plugin, wire) -> None:
    sent = restart(plugin, "device.factory_reset")
    wire.mute = "factoryReset"
    out = run(plugin, sent)
    assert out.status is S.PENDING
    time.sleep(33)
    seen = look(plugin, sent, out.provider_operation_ref)
    assert (seen.status, seen.error_code) == (S.TERMINAL, "expired_not_run")


def test_an_object_added_before_a_fault_is_not_refused(plugin, wire) -> None:
    sim("/control?addfault=1")
    add = order(
        "object.add", {"device": ONLINE, "object": MAPPING, "expect_instances": [1]}
    )
    out = run(plugin, add)
    assert (out.status, out.error_code) == (S.SUCCEEDED, "added_with_fault")
    assert value(plugin, ONLINE, f"{MAPPING}.{out.evidence['instance']}.Name") == ""


# -- 7 and 8 ---------------------------------------------------------------------


@pytest.mark.parametrize("name", ["*", "/.*/", "202BC1-BM632w-*"])
def test_a_pattern_is_not_a_device(plugin, wire, name: str) -> None:
    assert read(plugin, name, SSID).status is not QueryStatus.SUCCEEDED
    for payload in ({"serial_number": name}, {"device": name}):
        found = plugin.request_handler_for("acs.device.find.v1").query(
            query("acs.device.find.v1", payload)
        )
        assert found.status is not QueryStatus.SUCCEEDED


def test_a_password_is_refused_in_clear_and_in_a_script(plugin, wire) -> None:
    clear = order(
        "parameters.set",
        {"device": ONLINE, "expect": {}, "set": {KEY: typed("planted-clear")}},
    )
    assert run(plugin, clear).error_code == "secret_in_clear"
    for spec in (typed("planted-clear"), {"secret": "k", "type": "xsd:string"}):
        out = run(plugin, put("missing", 2, settings(values={KEY: spec})))
        assert out.error_code == "password_in_script"
    assert wire.posts == [] and nbi("presets", _id="auto-inform") == []


def test_wrong_address_range_reaches_nothing(plugin, wire) -> None:
    config = {**CONFIG, "address": "198.51.100.7"}
    refused = run(
        plugin,
        order(
            "device.reboot",
            {"device": ONLINE, "expect_marker": None},
            config=config,
        ),
    )
    assert refused.error_code == "target_refused" and wire.posts == []
