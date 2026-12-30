"""Dotmac Books comes up from nothing: its database steps on an empty database, its
first key and first administrator by the server's commands, and its web program,
which passes the start's checks and answers.

The walk of ``test_books_begun`` waits for this and nothing else. Needs
PostgreSQL. Written new, not run.
"""

from __future__ import annotations

from pathlib import Path

from app.books.application import APPLICATION as BOOKS
from app.frame.migrations import ini_of
from tests import books_set
from tests.scenarios.small_application import installed

#: What ``conftest`` lets a case load.
APPLICATION = BOOKS.package
PACKAGES = books_set.PACKAGES


def test_books_is_installed_and_starts(tmp_path: Path) -> None:
    with installed(ini_of(BOOKS), tmp_path) as books:
        books.walk("tests.small_applications.books_road", "make", "starts")
