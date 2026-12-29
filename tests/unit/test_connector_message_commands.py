"""Each sending connector turns the neutral message into its own command."""

from __future__ import annotations

from dotmac_connector_smtp.plugin import SmtpConnector
from dotmac_connector_whatsapp.plugin import WhatsAppConnector
from dotmac_integration.retry import Outcome, OutcomeStatus

_MESSAGE = {
    "dispatch_id": "d1",
    "address": "person@example.test",
    "subject": "s",
    "text": "made up",
    "html": None,
    "headers": {},
    "attachments": [],
}


def test_email_keeps_the_message_and_a_bounce_is_named() -> None:
    plugin = SmtpConnector()
    assert plugin.message_command("email", _MESSAGE) == _MESSAGE
    bounced = Outcome(status=OutcomeStatus.TERMINAL, error_code="smtp_bounced_550")
    assert plugin.receipt_status(bounced) == "bounced"


def test_whatsapp_sends_text_and_reads_its_own_report() -> None:
    plugin = WhatsAppConnector()
    command = plugin.message_command("whatsapp", {**_MESSAGE, "address": "000"})
    assert command["params"] == {"recipient": "000", "body": "made up"}
    seen = {"delivery_receipt": {"external_message_id": "m1", "status": "read"}}
    event = "whatsapp.message.status.v1"
    assert plugin.delivery_report(event, seen) == ("m1", "delivered")
    assert plugin.delivery_report(event, {}) is None
