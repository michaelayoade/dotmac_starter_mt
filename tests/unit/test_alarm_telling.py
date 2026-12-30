"""Who of a team is told, and which notice an alarm goes by. Not run."""

from __future__ import annotations

from uuid import uuid4

from dotmac_network_observability.telling import ALARM, OVER, SERIOUS, _ended
from dotmac_workforce.groups import _people


def test_a_reference_that_is_not_a_person_is_nobody() -> None:
    person = uuid4()
    assert _people([str(person), "badge-7"]) == [person]


def test_alarm_notices_are_withdrawn_when_the_alarm_ends() -> None:
    assert ALARM.still_valid is _ended
    assert SERIOUS.still_valid is _ended
    assert OVER.still_valid is None
