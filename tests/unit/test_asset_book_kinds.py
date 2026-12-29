"""Further kinds of book: only the ledger's posts, and each is picked by kind."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_assets import actions
from dotmac_assets.models import AssetBook


def _locked(*books: SimpleNamespace) -> SimpleNamespace:
    return SimpleNamespace(all=lambda model: list(books) if model is AssetBook else [])


def test_the_ledgers_book_is_the_one_without_a_kind() -> None:
    ledger = SimpleNamespace(book_kind_id=None)
    other = SimpleNamespace(book_kind_id=uuid4())
    locked = _locked(other, ledger)

    assert actions._ledger(locked) is ledger
    assert actions._book_in(locked, other.book_kind_id) is other
    assert actions._book_in(locked, uuid4()) is None


def test_a_further_books_run_and_assessment_post_nothing() -> None:
    further = SimpleNamespace(book_kind_id=uuid4())

    assert actions.run_entry(None, None, further) is None
    assert actions.valuation_entry(None, None, further) is None


def test_two_kinds_of_run_of_one_month_stand_beside_each_other() -> None:
    from dotmac_assets.models import WriteOffRun

    keys = {
        index.name: tuple(column.name for column in index.columns)
        for index in WriteOffRun.__table__.indexes
    }
    assert keys["uq_write_off_runs_kind_month"][-1] == "book_kind_id"
