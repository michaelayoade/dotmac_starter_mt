"""List states (U7 item 1): empty, no match, failed."""

from __future__ import annotations

import pytest
from dotmac_ui._empty_css import empty_css
from dotmac_ui.empty_parts import (
    EMPTY_WORD_IDS,
    KINDS,
    LIST_EMPTY,
    check_words,
    list_state,
)

from tests.unit import dotmac_ui_part_support as s

WORDS = {w: f"W-{w}" for w in EMPTY_WORD_IDS}
KW = {
    "empty_title": "E-title",
    "empty_message": "E-message",
    "create_label": "E-create",
    "create_url": "/x/new",
    "clear_url": "/x",
    "retry_url": "/x?page=2",
}


def _row(**over):
    kw = {**KW, **over}
    return s.macro(LIST_EMPTY, "list_empty_row")(3, WORDS, **kw)


def test_the_kind_is_chosen_with_failure_first() -> None:
    assert list_state(failed=False, filtered=False) == "empty"
    assert list_state(failed=False, filtered=True) == "no_match"
    assert list_state(failed=True, filtered=False) == "failed"
    assert list_state(failed=True, filtered=True) == "failed"
    assert set(KINDS) == {"empty", "no_match", "failed"}


def test_empty_names_the_list_and_offers_create() -> None:
    html = _row()
    assert 'data-list-empty="empty"' in html and "E-title" in html
    assert 'href="/x/new"' in html and "E-create" in html
    assert 'role="status"' in html and "W-clear_filters" not in html


def test_no_match_offers_clear_filters_and_is_polite() -> None:
    html = _row(filtered=True)
    assert 'data-list-empty="no_match"' in html and "W-no_match_title" in html
    assert 'href="/x"' in html and "data-filter-reset" in html
    assert 'role="status"' in html and "E-create" not in html


def test_failed_is_announced_offers_retry_and_never_reads_as_empty() -> None:
    html = _row(failed=True, filtered=True)
    assert 'data-list-empty="failed"' in html and 'role="alert"' in html
    assert "W-failed_title" in html and "W-failed_message" in html
    assert 'href="/x?page=2"' in html and "data-list-retry" in html
    assert "E-title" not in html and "W-no_match_title" not in html


def test_without_an_address_there_is_no_button() -> None:
    html = _row(failed=True, retry_url="")
    assert "<a " not in html


def test_the_row_spans_the_columns() -> None:
    assert 'colspan="3"' in _row() and "dmui-table__empty-row" in _row()


def test_output_is_escaped() -> None:
    assert "<b>" not in _row(empty_title="<b>x</b>") and "&lt;b&gt;" in _row(
        empty_title="<b>x</b>"
    )


def test_undeclared_words_are_refused() -> None:
    check_words(WORDS)
    with pytest.raises(ValueError):
        check_words({**WORDS, "retry": " "})
    with pytest.raises(ValueError):
        check_words({})


def test_no_style_no_script_no_fixed_word() -> None:
    s.check_no_style_or_script(LIST_EMPTY, _row(), _row(failed=True))
    s.check_no_visible_word(LIST_EMPTY)


def test_classes_are_published_and_styled() -> None:
    s.check_classes_published_and_styled(
        LIST_EMPTY, empty_css("--dmui-"), ("dmui-list-empty", "dmui-table__empty-row")
    )


def test_styles_use_tokens_and_cover_touch_and_phone() -> None:
    s.check_css_rules(empty_css)
    assert "transition" not in empty_css("--dmui-")
