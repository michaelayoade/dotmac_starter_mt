"""Value list (B3): the rules and the drawing. Words are the host's, not typed here."""

from __future__ import annotations

import re
from pathlib import Path

import dotmac_ui
import pytest
from dotmac_ui._value_list_css import value_list_css
from dotmac_ui.tokens import TOKENS_BY_NAME
from dotmac_ui.value_list import (
    E_ADD_CODE,
    E_DEFAULT_OFF,
    E_MEANING,
    E_NONE_ON,
    E_ORDER,
    E_REQUIRED_OFF,
    E_TONE,
    E_UNKNOWN,
    E_WORD_EMPTY,
    E_WORD_LONG,
    E_WORD_SHARED,
    TONES,
    VALUE_LIST,
    VALUE_LIST_WORD_IDS,
    check_value_list,
    check_words,
    offered,
    read_declared,
)
from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROOT = Path(dotmac_ui.template_dir())
JS = Path(dotmac_ui.static_dir()) / "dotmac-ui" / "js" / "value-list.js"
WORDS = {w: f"W-{w}" for w in VALUE_LIST_WORD_IDS}
DECLARED = [
    {
        "code": "open",
        "label": "Open",
        "tone": "info",
        "meaning": "open",
        "optional": False,
    },
    {"code": "waiting", "label": "Waiting", "tone": "warning", "meaning": "waiting"},
    {
        "code": "closed",
        "label": "Closed",
        "tone": "neutral",
        "meaning": "closed",
        "optional": False,
    },
    {"code": "spare", "label": "Spare", "tone": "neutral", "meaning": "open"},
]


def _declared():
    return read_declared(DECLARED, default_for_new="open")


def _errs(result, code):
    return result.errors.get(code, ())


def test_no_change_is_accepted_and_numbered_in_tens() -> None:
    result = check_value_list(_declared(), {})
    assert result.ok and [r.order for r in result.rows] == [0, 10, 20, 30]
    assert [r.code for r in result.rows] == ["open", "waiting", "closed", "spare"]


def test_rename_retone_reorder_and_switch_off_an_optional_value() -> None:
    result = check_value_list(
        _declared(),
        {
            "waiting": {
                "word": "On hold",
                "tone": "negative",
                "order": 5,
                "enabled": False,
            },
        },
    )
    assert result.ok
    waiting = next(r for r in result.rows if r.code == "waiting")
    assert (waiting.word, waiting.tone, waiting.enabled) == (
        "On hold",
        "negative",
        False,
    )
    assert [r.code for r in result.rows][:2] == [
        "open",
        "waiting",
    ]  # order 5 sits between 0 and 20
    assert "waiting" not in [r.code for r in offered(result.rows)]


def test_a_value_that_is_not_optional_cannot_be_switched_off() -> None:
    result = check_value_list(_declared(), {"closed": {"enabled": False}})
    assert E_REQUIRED_OFF in _errs(result, "closed") and not result.ok


def test_the_default_for_new_records_cannot_be_switched_off() -> None:
    result = check_value_list(_declared(), {"open": {"enabled": False}})
    assert E_DEFAULT_OFF in _errs(result, "open")


def test_two_values_may_not_share_a_word_in_any_case_even_when_off() -> None:
    result = check_value_list(
        _declared(), {"spare": {"word": "waiting"}, "waiting": {"enabled": False}}
    )
    assert E_WORD_SHARED in _errs(result, "spare") and E_WORD_SHARED in _errs(
        result, "waiting"
    )


def test_meaning_cannot_be_changed_only_shown() -> None:
    assert E_MEANING in _errs(
        check_value_list(_declared(), {"spare": {"meaning": "closed"}}), "spare"
    )
    assert check_value_list(
        _declared(), {"spare": {"meaning": "open"}}
    ).ok  # unchanged is fine


@pytest.mark.parametrize(
    ("edit", "error"),
    [
        ({"word": "  "}, E_WORD_EMPTY),
        ({"word": "x" * 81}, E_WORD_LONG),
        ({"tone": "purple"}, E_TONE),
        ({"order": -1}, E_ORDER),
        ({"order": 10000}, E_ORDER),
        ({"order": "abc"}, E_ORDER),
    ],
)
def test_bad_edits_are_refused_by_code(edit: dict, error: str) -> None:
    assert error in _errs(check_value_list(_declared(), {"spare": edit}), "spare")


def test_at_least_one_value_stays_on() -> None:
    all_off = {c: {"enabled": False} for c in ("open", "waiting", "closed", "spare")}
    assert E_NONE_ON in _errs(check_value_list(_declared(), all_off), "")


def test_values_cannot_be_added_unless_the_list_allows_it() -> None:
    assert E_UNKNOWN in _errs(
        check_value_list(_declared(), {"new": {"word": "New"}}), "new"
    )
    ok = check_value_list(
        _declared(), {"new": {"word": "New", "tone": "info"}}, tenant_may_add=True
    )
    assert ok.ok and "new" in [r.code for r in ok.rows]
    assert E_ADD_CODE in _errs(
        check_value_list(_declared(), {"Bad Code": {"word": "x"}}, tenant_may_add=True),
        "Bad Code",
    )


def test_declarations_are_read_by_shape_and_refused_when_malformed() -> None:
    class V:
        code, label, tone, meaning, optional = "x", "X", "info", "open", True

    assert read_declared([V()])[0].word == "X"
    for bad in (
        [{"code": "Bad"}],
        [{"code": "a", "tone": "purple"}],
        [{"code": "a"}, {"code": "a"}],
    ):
        with pytest.raises(ValueError):
            read_declared(bad)


def test_words_must_all_be_declared() -> None:
    assert check_words(WORDS) is WORDS
    with pytest.raises(ValueError):
        check_words({k: v for k, v in WORDS.items() if k != "required"})


# ---------------------------------------------------------------------- drawing


def _draw(rows):
    env = Environment(
        loader=FileSystemLoader(str(ROOT)), autoescape=True, undefined=StrictUndefined
    )
    module = env.get_template(VALUE_LIST.template).module
    tones = [(t, f"T-{t}") for t in TONES]
    return module.value_list(rows, tones, WORDS, "wk")


def _view(rows):
    return [
        {
            "code": r.code,
            "word": r.word,
            "tone": r.tone,
            "order": r.order,
            "enabled": r.enabled,
            "meaning": f"M-{r.meaning}",
            "optional": r.optional,
            "locked_on": r.default_for_new,
            "error": None,
        }
        for r in rows
    ]


def test_each_row_posts_word_tone_order_and_switch_with_the_meaning_read_only() -> None:
    html = _draw(_view(_declared()))
    for field in ("word", "tone", "order", "enabled"):
        assert f'name="wk-waiting-{field}"' in html
    assert "M-waiting" in html and 'name="wk-waiting-meaning"' not in html
    assert html.count("<li ") == 4


def test_a_required_value_is_drawn_on_and_cannot_be_unticked() -> None:
    html = _draw(_view(_declared()))
    block = next(b for b in html.split("<li ") if "wk-closed-enabled" in b)
    assert "checked" in block and "disabled" in block and "W-required" in block
    assert 'type="hidden" name="wk-closed-enabled" value="true"' in block
    spare = next(b for b in html.split("<li ") if "wk-spare-enabled" in b)
    assert "disabled" not in spare


def test_a_row_error_is_shown_and_linked_to_its_word_box() -> None:
    rows = _view(_declared())
    rows[3]["error"] = "E-shared word"
    html = _draw(rows)
    assert "E-shared word" in html and 'aria-invalid="true"' in html


def test_markup_is_escaped_and_has_no_style_or_script_or_fixed_word() -> None:
    rows = _view(_declared())
    rows[1]["word"] = '"><b>x</b>'
    html = _draw(rows)
    assert "<b>x</b>" not in html and "style=" not in html and "<script" not in html
    src = re.sub(
        r"\{#.*?#\}",
        "",
        (ROOT / VALUE_LIST.template).read_text(encoding="utf-8"),
        flags=re.S,
    )
    src = re.sub(r"\{%.*?%\}|\{\{.*?\}\}", "\x00", src, flags=re.S)
    text = re.sub(r"<[^>]*>", "\x00", src)
    assert [t for t in text.split("\x00") if re.search(r"[A-Za-z]", t.strip())] == []


def test_the_script_holds_no_visible_word() -> None:
    src = re.sub(r"//[^\n]*", "", JS.read_text(encoding="utf-8"))
    assert [
        s
        for s in re.findall(r"'([^'\n]{2,})'", src)
        if re.search(r"[A-Z][a-z]+ [a-z]+", s)
    ] == []


def test_styles_use_tokens_cover_every_class_and_serve_touch_and_phone() -> None:
    css = value_list_css("--dmui-")
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", css)
    names = set(re.findall(r"var\(--dmui-([a-z0-9-]+)\)", css))
    assert names <= set(TOKENS_BY_NAME), sorted(names - set(TOKENS_BY_NAME))
    existing = set(
        re.findall(
            r"\.([a-zA-Z_][\w-]*)",
            dotmac_ui.stylesheet_path().read_text(encoding="utf-8"),
        )
    )
    styled = set(re.findall(r"\.([a-zA-Z_][\w-]*)", css)) | existing
    own = {c for c in VALUE_LIST.classes if c.startswith("dmui-value-list")}
    assert own <= styled, sorted(own - styled)
    src = (ROOT / VALUE_LIST.template).read_text(encoding="utf-8")
    used = {c for attr in re.findall(r'class="([^"{}]*)"', src) for c in attr.split()}
    assert used <= VALUE_LIST.classes, sorted(used - VALUE_LIST.classes)
    assert (
        "pointer: coarse" in css and "2.75rem" in css and "max-width: 47.999rem" in css
    )
    assert "outline: none" not in css
