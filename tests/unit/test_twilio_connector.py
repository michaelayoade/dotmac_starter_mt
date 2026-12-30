"""SMS through Twilio, against a made-up answer."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from dotmac_connector_twilio.plugin import PLUGIN, TwilioConnector
from dotmac_integration.retry import OutcomeStatus

_CONFIG = {"account_sid": "AC" + "0" * 32, "sender": "Example"}


def _send(respond, body: str = "Hello"):
    plugin = TwilioConnector(transport=httpx.MockTransport(respond))
    return plugin.handler_for("messaging.send.v1")(
        SimpleNamespace(
            config=_CONFIG,
            secrets={"auth_token": "made-up"},
            payload=plugin.message_command(
                "sms", {"address": "+15005550006", "text": body}
            ),
        )
    )


def test_an_accepted_message_keeps_the_providers_id() -> None:
    outcome = _send(lambda _r: httpx.Response(201, json={"sid": "SM1"}))

    assert outcome.status is OutcomeStatus.SUCCEEDED
    assert outcome.provider_reference == "SM1"


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, OutcomeStatus.TERMINAL),
        (429, OutcomeStatus.RETRYABLE),
        (500, OutcomeStatus.RECONCILIATION_REQUIRED),
    ],
)
def test_the_answer_is_classified(status: int, expected: OutcomeStatus) -> None:
    assert _send(lambda _r: httpx.Response(status, json={})).status is expected


def test_a_message_too_long_is_not_sent() -> None:
    outcome = _send(lambda _r: pytest.fail("sent"), "x" * 1601)

    assert outcome.status is OutcomeStatus.TERMINAL


def test_it_sends_sms() -> None:
    assert dict(PLUGIN.message_channels) == {"sms": "messaging.send.v1"}
