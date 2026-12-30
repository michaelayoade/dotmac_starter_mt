"""A journal of a file that stands here already is found by its day, currency and
lines (D-2475). The question itself, asked of a ledger in memory. Not run."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_accounting.models import JournalEntry
from dotmac_accounting.same_entry import entry_here

from tests.unit.test_accounting_draft_void import TENANT, _draft, _setup, _void
from tests.unit.test_accounting_maintenance import db as _db

DAY = date(2026, 8, 19)
TEN, NONE = Decimal("10"), Decimal(0)


@pytest.fixture
def db() -> Iterator:
    yield from _db.__wrapped__()


def _asked(db, lines, day=DAY, currency="NGN", tenant=TENANT):
    return entry_here(db, tenant, day=day, currency=currency, lines=lines)


def test_the_same_lines_in_any_order_are_the_same_entry(db) -> None:
    scope, cash, capital = _setup(db)
    _draft(db, scope, cash, capital)
    said = [(cash.id, TEN, NONE), (capital.id, NONE, TEN)]

    assert _asked(db, said) == "JNL-1"
    assert _asked(db, said[::-1]) == "JNL-1"


def test_what_differs_in_one_thing_is_another_entry(db) -> None:
    scope, cash, capital = _setup(db)
    _draft(db, scope, cash, capital)
    said = [(cash.id, TEN, NONE), (capital.id, NONE, TEN)]
    halves = [(cash.id, Decimal(5), NONE), (cash.id, Decimal(5), NONE), said[1]]

    assert _asked(db, said, day=date(2026, 8, 20)) is None
    assert _asked(db, said, currency="USD") is None
    assert _asked(db, said, tenant=uuid4()) is None
    assert _asked(db, [(cash.id, NONE, TEN), (capital.id, TEN, NONE)]) is None
    assert _asked(db, halves) is None, "the same accounts over other lines"
    assert _asked(db, [(cash.id, Decimal(11), NONE)]) is None


def test_an_equal_one_is_found_behind_another_of_the_same_total(db) -> None:
    scope, cash, capital = _setup(db)
    _draft(db, scope, capital, cash, number="JNL-1")
    _draft(db, scope, cash, capital, number="JNL-2")

    said = [(cash.id, TEN, NONE), (capital.id, NONE, TEN)]
    assert _asked(db, said) == "JNL-2"


def test_one_with_an_old_number_is_known_by_that_and_not_by_its_lines(db) -> None:
    scope, cash, capital = _setup(db)
    made = _draft(db, scope, cash, capital)
    db.get(JournalEntry, made.id).old_number = "H-1"
    db.flush()

    assert _asked(db, [(cash.id, TEN, NONE), (capital.id, NONE, TEN)]) is None


def test_what_was_taken_back_holds_nothing(db) -> None:
    scope, cash, capital = _setup(db)
    _void(db, scope, _draft(db, scope, cash, capital).id)
    said = [(cash.id, TEN, NONE), (capital.id, NONE, TEN)]
    assert _asked(db, said) is None

    _draft(db, scope, cash, capital, number="JNL-2")
    assert _asked(db, said) == "JNL-2"
