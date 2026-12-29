"""The provider's calls about sent messages, from made-up calls."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from dotmac_connector_smtp.connection import endpoint_config
from dotmac_connector_smtp.zeptomail import BINDING, PLUGIN, ReportIngressHandler
from dotmac_integration.spi import IngressRequest

_KEY = "made-up-key"
_HANDLER = ReportIngressHandler()


def _call(
    event: str = "hardbounce",
    *,
    key: str = _KEY,
    reference: str | None = None,
    age: timedelta = timedelta(0),
) -> IngressRequest:
    data = json.dumps(
        {
            "event_name": event,
            "event_message": {
                "email_info": {"client_reference": reference or str(uuid4())}
            },
        }
    )
    at = int((datetime.now(UTC) - age).timestamp() * 1000)
    signed = base64.b64encode(
        hmac.new(key.encode(), data.encode(), hashlib.sha256).digest()
    ).decode()
    return IngressRequest(
        raw_body=urlencode({"eventData": data}).encode(),
        headers={"Producer-Signature": f"ts={at};s={signed};s-algorithm=HmacSHA256"},
    )


def _accepted(request: IngressRequest, secrets: dict[str, str]) -> bool:
    return _HANDLER.verify(request, config={}, secrets=secrets).accepted


def test_a_rightly_signed_call_is_taken() -> None:
    assert _accepted(_call(), {BINDING: _KEY})


@pytest.mark.parametrize(
    "request_",
    [_call(key="another-key"), _call(age=timedelta(hours=1)), IngressRequest()],
)
def test_a_call_not_so_signed_is_refused(request_: IngressRequest) -> None:
    assert not _accepted(request_, {BINDING: _KEY})


def test_without_a_key_nothing_is_taken() -> None:
    assert not _accepted(_call(), {})


@pytest.mark.parametrize(
    ("event", "said"),
    [("hardbounce", "bounced"), ("delivered", "delivered")],
)
def test_what_is_kept_names_no_address(event: str, said: str) -> None:
    reference = str(uuid4())
    events, _ = _HANDLER.normalize(_call(event, reference=reference), config={})
    assert PLUGIN.delivery_report("x", events[0].payload) == (reference, said)
    assert set(events[0].payload) == {"capability_id", "reference", "status"}


@pytest.mark.parametrize("event", ["softbounce", "open", "click", "made up"])
def test_anything_else_is_not_kept(event: str) -> None:
    assert _HANDLER.normalize(_call(event), config={}) == ((), None)


def test_a_repeated_call_has_the_same_identity() -> None:
    reference = str(uuid4())
    first, _ = _HANDLER.normalize(_call(reference=reference), config={})
    again, _ = _HANDLER.normalize(
        _call(reference=reference, age=timedelta(seconds=30)), config={}
    )
    assert first[0].provider_event_id == again[0].provider_event_id


@pytest.mark.parametrize("header", ["To", "Bcc", "X-Ref\r\nBcc"])
def test_the_reference_header_can_only_be_an_extension_header(header: str) -> None:
    config = {
        "host": "mail.example.test",
        "address": "192.0.2.10",
        "port": 587,
        "from_address": "sender@example.test",
        "reference_header": header,
    }
    with pytest.raises(RuntimeError):
        endpoint_config(config)
