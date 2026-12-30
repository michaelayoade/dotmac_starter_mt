"""A later bounce, from a made-up report."""

from __future__ import annotations

from dotmac_connector_smtp.bounces import PLUGIN, report_in

_REPORT = """\
Content-Type: multipart/report; report-type=delivery-status; boundary="b"

--b
Content-Type: text/plain

Undelivered.
--b
Content-Type: message/delivery-status

Reporting-MTA: dns; mail.example.com

Final-Recipient: rfc822; nobody@example.com
Action: {action}
Status: {status}

--b
Content-Type: text/rfc822-headers

Message-ID: <abc123@example.com>
Subject: Hello
--b--
"""


def _report(action: str = "failed", status: str = "5.1.1") -> bytes:
    return _REPORT.format(action=action, status=status).encode()


def test_a_permanent_failure_names_the_message() -> None:
    assert report_in(_report()) == ("<abc123@example.com>", "5.1.1")


def test_a_delay_is_not_a_bounce() -> None:
    assert report_in(_report("delayed", "4.4.7")) is None


def test_an_ordinary_message_is_nothing() -> None:
    assert report_in(b"Subject: hello\n\nHi") is None


def test_only_an_address_failure_blocks_the_address() -> None:
    held = {"message_id": "<a@example.com>", "status": "5.1.1"}

    assert PLUGIN.delivery_report("x", held) == ("<a@example.com>", "bounced")
    assert PLUGIN.delivery_report("x", {**held, "status": "5.2.2"}) == (
        "<a@example.com>",
        "rejected",
    )
