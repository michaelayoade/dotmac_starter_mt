"""Milestone 1: a company, its staff, their roles and sign-in in the smallest
application with People, from an empty database (``erp_people``).

The walk is ``erp_people_road``, each phase in a process of its own. Not here:
what the staff application proves alone (one's own role, the last administrator,
an invitation used twice: ``test_staff_application``), and the backup tools
themselves (the restore is a database made from the first one). An ending
ordered after the backup is lost with it (D-2542).
Needs PostgreSQL. Written new, not run.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.scenarios.small_application import installed

_INI = Path(__file__).with_name("erp_people.ini")
_ROAD = "tests.scenarios.erp_people_road"


@pytest.mark.journey("E47", "E49", "E78", "E79", "E80", also=True)
def test_a_company_takes_somebody_on_and_lets_them_go(tmp_path: Path) -> None:
    with installed(_INI, tmp_path) as app:
        app.walk(_ROAD, "make", "company", "cleo", "at_once", "ordered")
        app.walk(_ROAD, "left_on")
        with app.copied() as beside:
            beside.walk(_ROAD, "closed_all_the_same")
        app.walk(_ROAD, "all_on_again", "still_waiting")
        with app.restored(datetime.now(UTC)) as put_back:
            put_back.walk(_ROAD, "put_back_before")
        app.walk(_ROAD, "left", "switched_off")
        app.walk(_ROAD, "without_people", "with_people_again")
        with app.restored(datetime.now(UTC)) as put_back:
            put_back.walk(_ROAD, "after_restore")
