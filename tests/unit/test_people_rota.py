"""Shifts planned from a pattern, and whose shifts a person sees. Not run."""

from __future__ import annotations

import pytest
from dotmac_kernel.doctype import OWN_KINDS
from dotmac_people import rota
from dotmac_people.contracts import PeopleError
from dotmac_people.records import RotaShift


def test_hours_are_written_as_a_clock_time() -> None:
    assert rota._clock("08:30").minute == 30
    with pytest.raises(PeopleError):
        rota._clock("8h30")


def test_a_person_sees_only_their_own_published_shifts() -> None:
    assert OWN_KINDS["people.rota_shift"] == "employee_id"
    said = next(s for s in RotaShift.__kind__.shown if s.named == "My shifts")
    assert said.only == (
        ("status", ("published", "cancelled")),
        ("was_published", (True,)),
    )
    assert not said.actions and not said.changes
