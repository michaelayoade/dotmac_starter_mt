"""Letters about a discipline case are the case's, not staff letters. Not run."""

from __future__ import annotations

from dotmac_people import letters


def test_case_letters_are_kept_apart_from_staff_letters() -> None:
    assert letters.CASE_RECORD != letters.RECORD
    assert letters.CASE_CONTEXT != letters.CONTEXT
    held = {c.entry.code: c.entry for c in letters.module.contributions[:2]}
    assert held[letters.CASE_RECORD].right == "people.discipline_case.read"
