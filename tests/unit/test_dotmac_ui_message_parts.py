"""Messages after an action (U7 item 2): one host, errors stay, survives a redirect."""

from __future__ import annotations

import json

import pytest
from dotmac_ui._messages_css import messages_css
from dotmac_ui.message_parts import (
    MAX_MESSAGES,
    MESSAGE_HOST,
    MESSAGE_WORD_IDS,
    check_words,
    drawable_messages,
    pack_messages,
    read_message,
    unpack_messages,
)

from tests.unit import dotmac_ui_part_support as s

WORDS = {"messages": "W-messages", "dismiss": "W-dismiss"}


def _host(messages, leave_ms=6000):
    return s.macro(MESSAGE_HOST)(messages, WORDS, leave_ms)


def test_every_tone_is_drawn_with_the_right_announcement() -> None:
    html = _host(
        [
            {"tone": "negative", "text": "T-err"},
            {"tone": "warning", "text": "T-warn"},
            {"tone": "positive", "text": "T-ok"},
            {"tone": "info", "text": "T-info"},
        ]
    )
    assert html.count("data-message ") == 4
    assert 'role="alert"' in html and html.count('role="status"') == 3
    assert 'data-leave-ms="6000"' in html and 'aria-label="W-messages"' in html
    assert html.count('aria-label="W-dismiss"') == 4


def test_the_host_is_drawn_even_when_empty() -> None:
    html = _host([])
    assert "data-message-host" in html and "data-message " not in html


def test_errors_come_first_and_repeats_are_dropped() -> None:
    got = drawable_messages(
        [
            {"tone": "positive", "text": "a"},
            {"tone": "positive", "text": "a"},
            {"tone": "negative", "text": "e"},
        ]
    )
    assert [m.tone for m in got] == ["negative", "positive"]
    assert [m.leaves for m in got] == [False, True]


def test_at_most_a_few_are_drawn() -> None:
    many = [{"tone": "info", "text": f"m{i}"} for i in range(MAX_MESSAGES + 4)]
    assert len(drawable_messages(many)) == MAX_MESSAGES


def test_malformed_messages_are_refused() -> None:
    for bad in (
        {"tone": "purple", "text": "x"},
        {"tone": "info", "text": " "},
        {"tone": "info"},
        {"tone": "info", "text": "x" * 301},
    ):
        with pytest.raises(ValueError):
            read_message(bad)


def test_a_message_survives_a_redirect() -> None:
    packed = pack_messages(
        [{"tone": "positive", "text": "Saved é"}, {"tone": "negative", "text": "E"}]
    )
    back = unpack_messages(packed)
    assert [(m.tone, m.text) for m in back] == [
        ("negative", "E"),
        ("positive", "Saved é"),
    ]
    assert pack_messages([]) == ""
    assert unpack_messages("") == () and unpack_messages(None) == ()


def test_a_damaged_or_forged_value_is_dropped_not_drawn() -> None:
    for bad in (
        "not json",
        "{}",
        '[["purple","x"]]',
        '[["info"]]',
        json.dumps([["info", "x" * 400]]),
        "x" * 5000,
    ):
        assert unpack_messages(bad) == ()


def test_message_text_is_escaped_so_a_forged_value_cannot_inject() -> None:
    html = _host(unpack_messages(json.dumps([["info", "<script>x</script>"]])))
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_undeclared_words_are_refused() -> None:
    assert set(MESSAGE_WORD_IDS) == set(WORDS)
    check_words(WORDS)
    with pytest.raises(ValueError):
        check_words({"messages": "x"})


def test_no_style_no_script_no_fixed_word() -> None:
    s.check_no_style_or_script(MESSAGE_HOST, _host([{"tone": "info", "text": "x"}]))
    s.check_no_visible_word(MESSAGE_HOST)
    s.check_script_has_no_word("messages.js")


def test_classes_are_published_and_styled() -> None:
    s.check_classes_published_and_styled(
        MESSAGE_HOST, messages_css("--dmui-"), ("dmui-message",)
    )


def test_styles_use_tokens_and_cover_touch_and_phone() -> None:
    # The host stays in sight by the same rule at every width.
    s.check_css_rules(messages_css, phone=False)
    assert "position: sticky" in messages_css("--dmui-")
    assert "transition" not in messages_css("--dmui-")
