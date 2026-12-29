"""A message that names a provider's template."""

from __future__ import annotations

from uuid import UUID

from dotmac_connector_whatsapp.plugin import WhatsAppConnector
from dotmac_kernel.delivery_providers import OutboundMessage, ProviderTemplate

_ID = UUID(int=7)


def _message(**more: object) -> OutboundMessage:
    return OutboundMessage(
        dispatch_id=_ID,
        channel="whatsapp",
        address="+15550000000",
        body=None,
        category="inbox",
        text="made up",
        **more,  # type: ignore[arg-type]
    )


def test_the_template_is_part_of_the_fingerprint_only_when_named() -> None:
    plain = _message().request_fingerprint
    named = _message(template=ProviderTemplate("hello", "en", ("a",)))
    assert _message(template=None).request_fingerprint == plain
    assert named.request_fingerprint != plain


def test_the_given_values_fill_the_template() -> None:
    command = WhatsAppConnector().message_command(
        "whatsapp",
        {
            "address": "+15550000000",
            "text": "[hello] Ada",
            "template": {
                "name": "hello",
                "language": "en",
                "params": 1,
                "values": ["Ada"],
            },
        },
    )
    assert command["params"]["variables"] == {"1": "Ada"}
