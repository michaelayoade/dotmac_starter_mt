"""The health page says how many messages wait for want of a connection."""

from __future__ import annotations

from datetime import UTC, datetime

from dotmac_integration.health import waiting_lines

_EARLY, _LATE = datetime(2026, 6, 1, tzinfo=UTC), datetime(2026, 6, 2, tzinfo=UTC)


def test_one_line_a_channel_with_the_oldest_and_only_what_cannot_go() -> None:
    found = [
        ("email", "auth", None, 2, _LATE),
        ("email", "billing", None, 3, _EARLY),
        ("sms", "auth", None, 1, _LATE),
    ]
    lines = waiting_lines(found, lambda channel, _kind, _named: channel == "sms")
    assert [(line.value, line.since) for line in lines] == [
        ("5 waiting: no connection is on", _EARLY)
    ]
    assert waiting_lines(found, lambda *_: True) == []
