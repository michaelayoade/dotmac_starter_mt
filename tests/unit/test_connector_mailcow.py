"""The mailbox connector against a made-up server (new from the rules)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

pytest.importorskip("dotmac_connector_mailcow")

from dotmac_connector_mailcow import PLUGIN
from dotmac_connector_mailcow.plugin import (
    CAPABILITY_ID,
    CONTRACT,
    MailcowPlugin,
)
from dotmac_integration.declared import declared_contracts
from dotmac_integration.spi import (
    ProvisionApplyRequest,
    ProvisionObserveRequest,
    ProvisionResultStatus,
    ProvisionStep,
)
from dotmac_people.mailbox_link import module as mailbox_link

_CONFIG = {
    "server": "https://mail.example.test",
    "domain": "example.test",
    "quota_mb": 1024,
}
_ADDRESS, _MARK = "ada.obi@example.test", "dotmac-1"


class _Server:
    def __init__(self) -> None:
        self.boxes: dict[str, dict[str, Any]] = {}
        self.aliases: list[str] = []
        self.posted: list[str] = []
        self.down = False
        self.lose = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("down", request=request)
        path = request.url.path.removeprefix("/api/v1")
        if path == "/get/alias/all":
            return httpx.Response(200, json=[{"address": a} for a in self.aliases])
        if path.startswith("/get/mailbox/"):
            found = self.boxes.get(path.rsplit("/", 1)[1])
            return httpx.Response(200, json=found or {})
        body = json.loads(request.content)
        self.posted.append(path)
        if path == "/add/mailbox":
            address = f"{body['local_part']}@{body['domain']}"
            self.boxes[address] = {
                "username": address,
                "active_int": 1,
                "tags": body["tags"],
            }
        else:
            for address in body["items"]:
                attr = body["attr"]
                if "active" in attr:
                    self.boxes[address]["active_int"] = int(attr["active"])
        if self.lose:
            raise httpx.ReadTimeout("lost", request=request)
        return httpx.Response(200, json=[{"type": "success"}])


def _apply(server: _Server, operation: str, address: str = _ADDRESS, **secrets: str):
    handler = MailcowPlugin(httpx.MockTransport(server)).provisioning_handler_for(
        CAPABILITY_ID
    )
    return handler.apply(
        ProvisionApplyRequest(
            capability_id=CAPABILITY_ID,
            command_id="c",
            operation_ref="o",
            plan_hash="h",
            step=ProvisionStep(
                step_key="change",
                endpoint_code=operation,
                input={"operation": operation, "address": address, "mark": _MARK},
            ),
            config=_CONFIG,
            secrets={"api_key": "made-up-key", **secrets},
            idempotency_key="k",
        )
    )


def _observe(server: _Server, operation: str):
    handler = MailcowPlugin(httpx.MockTransport(server)).provisioning_handler_for(
        CAPABILITY_ID
    )
    return handler.observe(
        ProvisionObserveRequest(
            capability_id=CAPABILITY_ID,
            command_id="c",
            operation_ref="o",
            plan_hash="h",
            step_key="change",
            provider_operation_ref="",
            target={"operation": operation, "address": _ADDRESS, "mark": _MARK},
            config=_CONFIG,
            secrets={"api_key": "made-up-key"},
        )
    )


def test_the_connector_claims_the_published_contract() -> None:
    (published,) = declared_contracts("example", [mailbox_link])
    assert published.capability_id == CAPABILITY_ID
    assert published.owner.module == "people"
    assert published.contract_digest == CONTRACT
    assert PLUGIN.manifest.egress.hosts == ()


@pytest.mark.parametrize("tags", [[], ["dotmac-2"]])
def test_an_address_that_exists_is_never_taken_over(tags: list[str]) -> None:
    server = _Server()
    server.boxes[_ADDRESS] = {"username": _ADDRESS, "active_int": 1, "tags": tags}
    for operation in ("make", "first_password", "suspend"):
        done = _apply(server, operation, password="made-up-words")
        assert done.status == ProvisionResultStatus.TERMINAL
        assert done.error_code in ("address_taken", "not_ours")
    assert server.posted == []


def test_an_alias_is_an_address_in_use() -> None:
    server = _Server()
    server.aliases = [_ADDRESS]
    assert _apply(server, "make").error_code == "address_taken"
    assert server.posted == []


def test_made_twice_gives_one() -> None:
    server = _Server()
    assert _apply(server, "make").status == ProvisionResultStatus.SUCCEEDED
    assert _apply(server, "make").status == ProvisionResultStatus.SUCCEEDED
    assert server.posted == ["/add/mailbox"]


def test_a_lost_answer_is_looked_up_and_not_sent_again() -> None:
    server = _Server()
    server.lose = True
    assert _apply(server, "make").status == ProvisionResultStatus.AMBIGUOUS
    assert _observe(server, "make").status == ProvisionResultStatus.SUCCEEDED
    assert server.posted == ["/add/mailbox"]
    server.boxes.clear()
    assert _observe(server, "make").error_code == "not_made"


def test_a_server_that_does_not_answer_is_tried_again() -> None:
    server = _Server()
    server.down = True
    for operation in ("make", "suspend"):
        assert _apply(server, operation).status == ProvisionResultStatus.RETRYABLE


@pytest.mark.parametrize(
    ("address", "code"),
    [
        ("ada@elsewhere.test", "other_domain"),
        ("postmaster@example.test", "reserved_name"),
    ],
)
def test_the_connector_is_the_fence(address: str, code: str) -> None:
    server = _Server()
    assert _apply(server, "make", address).error_code == code
    assert server.posted == []


def test_suspended_and_a_first_password_never_opens_it_again() -> None:
    server = _Server()
    _apply(server, "make")
    assert _apply(server, "suspend").status == ProvisionResultStatus.SUCCEEDED
    assert server.boxes[_ADDRESS]["active_int"] == 0
    late = _apply(server, "first_password", password="made-up-words")
    assert late.error_code == "box_closed"
    assert server.boxes[_ADDRESS]["active_int"] == 0
