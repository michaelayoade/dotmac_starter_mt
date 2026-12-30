"""The timers about waiting are off until somebody switches them on."""

from __future__ import annotations

from dotmac_inbox.silence import CLOSE_AFTER
from dotmac_inbox_operations.screens import timers


def test_nothing_is_closed_or_sent_by_default() -> None:
    assert CLOSE_AFTER.default == 0
    assert timers.REMIND_AFTER.default == 0
    assert timers.TELL_PLACE.default is False
