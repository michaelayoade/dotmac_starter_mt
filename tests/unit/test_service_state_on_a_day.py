"""What a service was on a past day, and where that isn't known."""

from __future__ import annotations

from datetime import UTC, datetime

from dotmac_services.contracts import ServiceStatus
from dotmac_services.past import Unknown, _read

_ORDERED, _ON = ServiceStatus.ORDERED, ServiceStatus.ACTIVE
_OFF, _ENDED = ServiceStatus.SUSPENDED, ServiceStatus.TERMINATED


def _at(day: int) -> datetime:
    return datetime(2030, 1, day, 12, tzinfo=UTC)


_LINES = [(_ORDERED, _ON, _at(5)), (_ON, _OFF, _at(10))]


def test_the_line_in_force_at_the_end_of_the_day_is_the_state() -> None:
    assert _read(_LINES, _OFF, _at(1), _at(4)) == _ORDERED
    assert _read(_LINES, _OFF, _at(1), _at(8)) == _ON
    assert _read(_LINES, _OFF, _at(1), _at(20)) == _OFF


def test_what_the_lines_do_not_say_is_not_guessed() -> None:
    assert _read([], _ON, _at(1), _at(8)) == Unknown.NO_LINE
    assert _read(_LINES, _OFF, _at(9), _at(4)) == Unknown.RECORDED_LATER
    assert _read(_LINES[1:], _OFF, _at(1), _at(8)) == Unknown.BEFORE_THE_FIRST_LINE
    assert _read(_LINES, _ENDED, _at(1), _at(20)) == Unknown.A_LINE_IS_MISSING
    broken = [_LINES[0], (_OFF, _ENDED, _at(10))]
    assert _read(broken, _ENDED, _at(1), _at(8)) == Unknown.A_LINE_IS_MISSING
