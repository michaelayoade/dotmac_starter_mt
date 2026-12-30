"""A hire who never comes is ended before the start day (A5)."""

from __future__ import annotations

import inspect

from dotmac_people import work
from dotmac_people.staff_forms import EMPLOYEE_ACTIONS


def test_ending_can_say_did_not_start() -> None:
    assert "did_not_start" in inspect.signature(work.end_employment).parameters
    action = next(a for a in EMPLOYEE_ACTIONS if a.code == "end_employment")
    assert "did_not_start" in {f.name for f in action.ask}
