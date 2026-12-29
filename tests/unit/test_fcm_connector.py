"""Push through Firebase, against made-up answers."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from dotmac_connector_fcm import plugin as fcm
from dotmac_integration.retry import OutcomeStatus

_SECRET = json.dumps({"client_email": "made-up@example.com", "private_key": "made-up"})


@pytest.fixture(autouse=True)
def _signed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fcm, "_assertion", lambda email, key: "made-up")


def _send(respond, secret: str = _SECRET):
    plugin = fcm.FcmConnector(transport=httpx.MockTransport(respond))
    return plugin.handler_for("messaging.send.v1")(
        SimpleNamespace(
            config={"project_id": "made-up-project"},
            secrets={"service_account": secret},
            payload=plugin.message_command(
                "push", {"address": "made-up-phone", "text": "Hello"}
            ),
        )
    )


def _answers(status: int, body: dict[str, str] | None = None):
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == fcm.SIGN_IN_HOST:
            return httpx.Response(200, json={"access_token": "made-up"})
        return httpx.Response(status, json=body or {})

    return respond


def test_an_accepted_message_keeps_the_providers_name() -> None:
    outcome = _send(_answers(200, {"name": "projects/x/messages/1"}))

    assert outcome.status is OutcomeStatus.SUCCEEDED
    assert outcome.provider_reference == "projects/x/messages/1"


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, OutcomeStatus.TERMINAL),
        (404, OutcomeStatus.TERMINAL),
        (429, OutcomeStatus.RETRYABLE),
        (500, OutcomeStatus.RECONCILIATION_REQUIRED),
    ],
)
def test_the_answer_is_classified(status: int, expected: OutcomeStatus) -> None:
    assert _send(_answers(status)).status is expected


def test_without_a_credential_nothing_leaves() -> None:
    outcome = _send(lambda _r: pytest.fail("sent"), "not json")

    assert outcome.status is OutcomeStatus.RETRYABLE


def test_it_sends_push_and_only_to_two_hosts() -> None:
    assert dict(fcm.PLUGIN.message_channels) == {"push": "messaging.send.v1"}
    assert fcm.MANIFEST.egress.hosts == (fcm.SIGN_IN_HOST, fcm.API_HOST)
