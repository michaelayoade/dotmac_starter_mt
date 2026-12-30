"""An event that is being delivered says when it happened; outside one, nothing."""

from datetime import UTC, datetime

from dotmac_kernel.notice_road import delivering, event_time


def test_event_time_is_read_only_inside_a_delivery() -> None:
    at = datetime(2026, 1, 1, tzinfo=UTC)
    assert event_time() is None
    with delivering(lambda: at):
        assert event_time() == at
    assert event_time() is None
