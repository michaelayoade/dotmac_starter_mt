"""What the sending connectors say their channels can do."""

from dotmac_connector_meta_social.plugin import PLUGIN as META
from dotmac_connector_smtp.plugin import SmtpConnector
from dotmac_connector_twilio.plugin import PLUGIN as TWILIO


def test_meta_only_replies_within_a_day() -> None:
    said = {channel.code: channel for channel in META.channels}
    for code in META.message_channels:
        assert not said[code].sends and not said[code].marketing
        assert said[code].reply_window_hours == 24


def test_meta_reply_names_the_connections_own_account() -> None:
    command = META.message_command_for(
        "instagram_dm",
        {"address": "9", "text": "hello"},
        {"instagram_account_id": "ig1"},
    )
    assert command["params"]["provider_account_id"] == "ig1"


def test_email_and_sms_claim_no_delivery_report() -> None:
    assert not SmtpConnector.channels[0].reports_delivery
    assert not TWILIO.channels[0].reports_delivery
