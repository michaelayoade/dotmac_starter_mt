"""The cost as booked is its own figure: a revaluation leaves it."""

from __future__ import annotations

import inspect

from dotmac_assets import actions, booked_cost, books


def test_recording_and_correcting_move_it() -> None:
    assert "row.cost = row.booked_cost = cost" in inspect.getsource(books.record_cost)
    source = inspect.getsource(books.correct_bought_cost)
    assert "one.booked_cost += difference" in source


def test_a_revaluation_never_writes_it() -> None:
    assert "booked_cost" not in inspect.getsource(actions)


def test_purchasing_is_given_a_function_for_it() -> None:
    assert booked_cost is books.booked_cost


def test_a_correction_is_kept_when_an_assessment_is_undone() -> None:
    """As a row of its own, read back by the undo; nothing booked is rewritten."""
    source = inspect.getsource(books.correct_bought_cost)
    assert "AssetCostChange(" in source
    assert "AssetValuation" not in source
    assert "cost_since(" in inspect.getsource(actions._undo_valuation)


def test_a_bought_assets_cost_is_not_typed_by_hand() -> None:
    assert "if asset.bought_ref" in inspect.getsource(actions._cost)
