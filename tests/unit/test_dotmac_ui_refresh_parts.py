# ruff: noqa: E501
"""Loading and in-place refresh (U7 item 3): the markup, words and styles."""

from __future__ import annotations

import pytest
from dotmac_ui._refresh_css import refresh_css
from dotmac_ui.refresh_parts import (
    DEFAULT_DELAY_MS,
    LIST_REFRESH,
    REFRESH_WORD_IDS,
    check_words,
    delay_ms,
)

from tests.unit import dotmac_ui_part_support as s

WORDS = {w: f"W-{w}" for w in REFRESH_WORD_IDS}


def _region(retry_url="/customers?page=2", delay=250):
    env = s.env()
    tpl = env.from_string(
        '{% from "dotmac_ui/components/list_refresh.html" import list_refresh, list_part %}'
        '{% call list_refresh("customers", words, delay, retry_url) %}'
        '{% call list_part("table") %}<table></table>{% endcall %}'
        '{% call list_part("pages") %}<nav></nav>{% endcall %}'
        "{% endcall %}"
    )
    return tpl.render(words=WORDS, delay=delay, retry_url=retry_url)


def test_the_region_names_itself_its_delay_and_its_parts() -> None:
    html = _region()
    assert 'id="customers"' in html and "data-list-refresh" in html
    assert 'data-delay-ms="250"' in html
    assert html.count("data-list-part=") == 2
    assert 'data-list-part="table"' in html and 'data-list-part="pages"' in html
    assert html.count('tabindex="-1"') == 2


def test_busy_and_failed_notices_start_hidden_and_are_announced() -> None:
    html = _region()
    assert "data-list-busy hidden" in html and "data-list-failed hidden" in html
    assert 'role="alert"' in html and 'role="status"' in html
    assert "W-refreshing" in html and "W-refresh_failed" in html
    assert (
        "data-list-again" in html
        and 'href="/customers?page=2"' in html
        and "W-retry" in html
    )
    assert "data-list-announce" in html


def test_without_a_retry_address_there_is_no_retry_button() -> None:
    assert "data-list-again" not in _region(retry_url="")


def test_the_delay_is_a_whole_non_negative_number_else_the_default() -> None:
    assert delay_ms(0) == 0 and delay_ms(450) == 450
    for bad in (-1, "300", None, 1.5, True):
        assert delay_ms(bad) == DEFAULT_DELAY_MS


def test_undeclared_words_are_refused() -> None:
    check_words(WORDS)
    with pytest.raises(ValueError):
        check_words({"refreshing": "x", "retry": " "})


def test_no_style_no_script_no_fixed_word() -> None:
    s.check_no_style_or_script(LIST_REFRESH, _region())
    s.check_no_visible_word(LIST_REFRESH)
    s.check_script_has_no_word("list-refresh.js")


def test_classes_are_published_and_styled() -> None:
    s.check_classes_published_and_styled(
        LIST_REFRESH, refresh_css("--dmui-"), ("dmui-list-refresh", "dmui-list-part")
    )


def test_styles_use_tokens_and_cover_touch_phone_and_reduced_motion() -> None:
    s.check_css_rules(refresh_css)
    css = refresh_css("--dmui-")
    assert "prefers-reduced-motion: reduce" in css
    assert css.index("animation: none") > css.index("prefers-reduced-motion")
    assert "transition" not in css


def test_the_script_never_swaps_a_response_it_cannot_match_and_keeps_the_form() -> None:
    src = s.script_path("list-refresh.js").read_text(encoding="utf-8")
    assert "data-list-part" in src and "replaceWith" in src
    assert "innerHTML" not in src  # a response is never written as markup
