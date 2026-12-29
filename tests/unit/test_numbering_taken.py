"""The exact texts the module asks an application about — the pure half."""

from __future__ import annotations

from datetime import date

import pytest
from dotmac_numbering import NumberingError, SeriesConfiguration
from dotmac_numbering.service import _first_untaken, _shows_only_what_restarts

JAN = date(2026, 1, 15)


def _series(**kw: object) -> SeriesConfiguration:
    base: dict[str, object] = {"series_code": "s", "prefix": "CUST", "min_digits": 5}
    base.update(kw)
    return SeriesConfiguration(**base)  # type: ignore[arg-type]


def _ask(stored: set[str], asked: list[list[str]] | None = None):
    def taken(texts):
        if asked is not None:
            asked.append(list(texts))
        return [text for text in texts if text in stored]

    return taken


def _free(stored: set[str], start: int, **kw: object) -> int:
    return _first_untaken(_ask(stored), _series(**kw), JAN, start, series_code="s")


@pytest.mark.parametrize(
    ("kw", "expected"),
    [
        ({}, True),
        ({"include_year": True, "reset_policy": "yearly"}, True),
        (
            {"include_year": True, "include_month": True, "reset_policy": "monthly"},
            True,
        ),
        # A year or a month shown but not restarted on may be any year or month.
        ({"include_year": True}, False),
        ({"include_year": True, "include_month": True}, False),
        (
            {"include_year": True, "include_month": True, "reset_policy": "yearly"},
            False,
        ),
    ],
)
def test_the_texts_are_written_only_when_all_that_is_shown_restarts(kw, expected):
    assert _shows_only_what_restarts(_series(**kw)) is expected


def test_a_value_is_taken_in_any_width_from_the_formats_own_to_twelve():
    assert _free({"CUST-000000000123"}, 123) == 124
    assert _free({"CUST-000123"}, 123) == 124
    assert _free({"CUST-0123", "CUST-123", "CUST-0000000000123"}, 123) == 123


def test_round_after_round_until_a_value_is_free():
    stored = {f"CUST-{n:0{5 + n % 8}d}" for n in range(1, 5001)}
    asked: list[list[str]] = []
    assert (
        _first_untaken(_ask(stored, asked), _series(), JAN, 1, series_code="s") == 5001
    )
    assert [len(texts) // 8 for texts in asked[:4]] == [10, 100, 1000, 1000]


def test_a_value_far_ahead_causes_no_jump():
    assert _free({"CUST-00001", "CUST-999999999999", "CUST-900000"}, 1) == 2


def test_a_value_of_more_than_twelve_digits_is_free():
    assert _free({"CUST-999999999999"}, 999_999_999_999) == 10**12


@pytest.mark.parametrize(
    ("kw", "stored", "expected"),
    [
        ({"suffix": "NG"}, {"CUST-00001-NG", "CUST-000002-NG", "CUST-00003"}, 3),
        (
            {"prefix": "SL2026", "separator": "", "min_digits": 4},
            {"SL20260001", "SL202600002", "SL20265", "SL20270003"},
            3,
        ),
        (
            {"include_year": True, "reset_policy": "yearly"},
            {"CUST-2026-00001", "CUST-2025-00002"},
            2,
        ),
    ],
)
def test_suffixes_fixed_digits_and_the_period(kw, stored, expected):
    assert _free(stored, 1, **kw) == expected


def test_a_text_that_was_not_asked_about_is_refused():
    with pytest.raises(NumberingError) as refused:
        _first_untaken(lambda texts: ["cust-00001"], _series(), JAN, 1, series_code="s")
    assert refused.value.code == "numbering.unusable_document_answer"
