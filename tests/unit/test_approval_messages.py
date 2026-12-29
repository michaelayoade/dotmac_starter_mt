"""Who decides and who asked are told; the record's words stay on the screen."""

from __future__ import annotations

from dotmac_approvals.reminders import (
    DECIDED,
    LOWERED,
    NOBODY,
    STAND_IN_GONE,
    TEXTS,
    TO_DECIDE,
    WAITING,
    WITHDRAWN,
)
from dotmac_approvals.settings import TELL_WITHIN_DAYS


def test_each_message_has_a_starting_text() -> None:
    assert {text.code for text in TEXTS} == {
        one.code
        for one in (
            WAITING,
            TO_DECIDE,
            DECIDED,
            WITHDRAWN,
            NOBODY,
            STAND_IN_GONE,
            LOWERED,
        )
    }


def test_no_message_carries_the_reason_of_the_record() -> None:
    for notice in (WAITING, TO_DECIDE, DECIDED, WITHDRAWN, NOBODY, STAND_IN_GONE):
        assert not {"reason", "purpose", "note"} & set(notice.variables)


def test_an_untold_decision_is_still_told_for_a_week() -> None:
    assert TELL_WITHIN_DAYS.default == 7
