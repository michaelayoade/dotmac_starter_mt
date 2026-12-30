"""B01 on Dotmac Books itself, from an empty database: a business starts and opens
its books, with one owner and no mail server; the same after a restart; and a
second installation on the same server knows nothing of the first.

The walk is ``books_road``. Not here, for the pages are not there yet: setting up
in one go, payment terms, the company's tax treatment, and an invitation the
owner sends without the server's command.
Needs PostgreSQL. Written new, not run.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.books.application import APPLICATION as BOOKS
from app.frame.migrations import ini_of
from tests import books_set
from tests.scenarios.small_application import installed

_ROAD = "tests.small_applications.books_road"
#: What ``conftest`` lets a case load.
APPLICATION = BOOKS.package
PACKAGES = books_set.PACKAGES


@pytest.mark.journey("E1", "E78", "E79", also=True)
def test_a_business_starts_and_opens_its_books(tmp_path: Path) -> None:
    ini = ini_of(BOOKS)
    first_place, second_place = tmp_path / "first", tmp_path / "second"
    first_place.mkdir()
    second_place.mkdir()
    with installed(ini, first_place) as first, installed(ini, second_place) as second:
        first.walk(_ROAD, "make", "begun", "again")
        second.walk(_ROAD, "make")
        state = json.loads(second.state.read_text())
        state["of_the_first"] = json.loads(first.state.read_text())["cookies"]["admin"]
        second.state.write_text(json.dumps(state))
        second.walk(_ROAD, "beside")
