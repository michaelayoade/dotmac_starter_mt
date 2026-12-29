# ruff: noqa: E501
"""Form parts (U7 item 6): steps, repeatable rows, date range, condition rows."""

from __future__ import annotations

import pytest
from dotmac_ui._form_parts_css import form_parts_css
from dotmac_ui.form_parts import (
    CONDITION_WORD_IDS,
    FILTER_ADVANCED,
    MAX_CONDITIONS,
    RANGE_WORD_IDS,
    REPEAT_WORD_IDS,
    REPEATABLE_ROWS,
    STEP_LIST,
    STEP_WORD_IDS,
    check_condition_words,
    check_range_words,
    check_repeat_words,
    check_step_words,
    date_range_valid,
    read_conditions,
    step_state,
)

from tests.unit import dotmac_ui_part_support as s

STEPS_W = {w: f"W-{w}" for w in STEP_WORD_IDS}
REP_W = {w: f"W-{w}" for w in REPEAT_WORD_IDS}
RANGE_W = {w: f"W-{w}" for w in RANGE_WORD_IDS}
COND_W = {w: f"W-{w}" for w in CONDITION_WORD_IDS}


def _steps(steps):
    return s.macro(STEP_LIST)(steps, STEPS_W)


def _rows(rows, **kw):
    tpl = s.env().from_string(
        '{% from "dotmac_ui/components/repeatable_rows.html" import repeatable_rows %}'
        '{% call(row, i) repeatable_rows("lines", rows, words, min_rows, max_rows, blank) %}'
        '<input name="lines-{{ i }}-code" id="f-lines-{{ i }}-code" value="{{ row.code if row else \'\' }}">'
        "{% endcall %}"
    )
    return tpl.render(
        rows=rows,
        words=REP_W,
        min_rows=kw.get("min_rows", 1),
        max_rows=kw.get("max_rows", 5),
        blank=kw.get("blank", 0),
    )


def _cond(rows, blank=1):
    return s.macro(FILTER_ADVANCED, "condition_rows")(
        "cond",
        [("status", "L-status"), ("seg", "L-seg")],
        [("is", "L-is"), ("not", "L-not")],
        rows,
        COND_W,
        0,
        0,
        blank,
    )


# ------------------------------------------------------------------- the steps


def test_steps_show_state_in_words_and_mark_the_current_one() -> None:
    html = _steps(
        [
            {"label": "L-a", "state": "done", "href": "/a"},
            {"label": "L-b", "state": "current"},
            {"label": "L-c", "state": "upcoming"},
        ]
    )
    assert html.count("<li") == 3 and html.count('aria-current="step"') == 1
    assert "W-done" in html and "W-current" in html and "W-upcoming" in html
    assert 'aria-label="W-steps"' in html and 'href="/a"' in html


def test_only_a_finished_step_links_back_and_unknown_state_is_upcoming() -> None:
    html = _steps(
        [
            {"label": "L-a", "state": "current", "href": "/a"},
            {"label": "L-b", "state": "bogus", "href": "/b"},
        ]
    )
    assert "<a " not in html and "dmui-step--upcoming" in html
    assert step_state("bogus") == "upcoming" and step_state(None) == "upcoming"
    assert step_state("done") == "done"


# ------------------------------------------------------------ repeatable rows


def test_rows_are_numbered_and_blank_rows_are_added_for_use_without_script() -> None:
    html = _rows([{"code": "A"}, {"code": "B"}], blank=2)
    for i in range(4):
        assert f'name="lines-{i}-code"' in html
    assert 'value="A"' in html and 'value="B"' in html


def test_a_template_row_carries_the_placeholder_index() -> None:
    html = _rows([{"code": "A"}])
    tpl = html[html.index("<template") : html.index("</template>")]
    assert 'name="lines-__index__-code"' in tpl and 'value=""' in tpl


def test_buttons_start_hidden_and_the_limits_and_words_are_in_the_markup() -> None:
    html = _rows([{"code": "A"}], min_rows=1, max_rows=3)
    assert 'data-min="1"' in html and 'data-max="3"' in html
    assert "data-repeat-add hidden" in html
    assert 'data-word-added="W-row_added"' in html and "W-add" in html
    assert 'aria-label="W-move_up"' in html and "W-remove" in html
    assert 'role="status"' in html and "data-repeat-status" in html


# ---------------------------------------------------------- date range, filters


def test_date_range_is_a_labelled_group_with_two_date_fields() -> None:
    html = s.macro(FILTER_ADVANCED)(
        "from", "to", "L-range", RANGE_W, from_value="2026-12-01", to_value="2026-12-31"
    )
    assert "<fieldset" in html and "L-range" in html
    assert html.count('type="date"') == 2 and 'value="2026-12-01"' in html
    assert 'data-invalid-text="W-range_invalid"' in html
    assert "W-from" in html and "W-to" in html


def test_date_range_valid_is_ordered_open_or_refused() -> None:
    assert date_range_valid("2026-12-01", "2026-12-31")
    assert date_range_valid("2026-12-05", "2026-12-05")
    assert date_range_valid("", "2026-12-31") and date_range_valid(None, None)
    assert not date_range_valid("2026-12-31", "2026-12-01")
    assert not date_range_valid("12/01/2026", "2026-12-31")
    assert not date_range_valid("2026-02-30", "")


def test_condition_rows_draw_field_operator_value_per_row() -> None:
    html = _cond([{"field": "seg", "operator": "not", "value": "biz"}])
    assert 'name="cond-0-field"' in html and 'name="cond-0-operator"' in html
    assert 'name="cond-0-value"' in html and 'name="cond-1-field"' in html
    assert "L-status" in html and "L-is" in html and 'value="biz"' in html
    assert '<option value="seg" selected>' in html


def test_reading_conditions_back_refuses_what_was_not_declared() -> None:
    kw = {"fields": ("status", "seg"), "operators": ("is", "not")}
    form = {
        "cond-0-field": "status",
        "cond-0-operator": "is",
        "cond-0-value": " act ",
        "cond-1-field": "",
        "cond-1-operator": "",
        "cond-1-value": "",
    }
    got = read_conditions(form, "cond", **kw)
    assert [(c.field, c.operator, c.value) for c in got] == [("status", "is", "act")]
    for bad in (
        {"cond-0-field": "password", "cond-0-operator": "is", "cond-0-value": "x"},
        {"cond-0-field": "status", "cond-0-operator": "drop", "cond-0-value": "x"},
        {"cond-0-field": "status", "cond-0-operator": "is", "cond-0-value": ""},
    ):
        with pytest.raises(ValueError):
            read_conditions(bad, "cond", **kw)
    with pytest.raises(ValueError):
        read_conditions({}, "Bad Name", **kw)


def test_too_many_conditions_are_refused() -> None:
    form = {}
    for i in range(MAX_CONDITIONS + 1):
        form.update({f"c-{i}-field": "a", f"c-{i}-operator": "is", f"c-{i}-value": "x"})
    with pytest.raises(ValueError):
        read_conditions(form, "c", fields=("a",), operators=("is",))


def test_output_is_escaped() -> None:
    assert "<b>" not in _steps([{"label": "<b>x</b>", "state": "done"}])
    assert "<b>" not in _rows([{"code": "<b>x</b>"}])


def test_undeclared_words_are_refused() -> None:
    for check, words, ids in (
        (check_step_words, STEPS_W, STEP_WORD_IDS),
        (check_repeat_words, REP_W, REPEAT_WORD_IDS),
        (check_range_words, RANGE_W, RANGE_WORD_IDS),
        (check_condition_words, COND_W, CONDITION_WORD_IDS),
    ):
        check(words)
        with pytest.raises(ValueError):
            check({**words, ids[0]: " "})


# --------------------------------------------------------------- house rules


@pytest.mark.parametrize("contract", [STEP_LIST, REPEATABLE_ROWS, FILTER_ADVANCED])
def test_no_inline_style_script_or_fixed_word(contract) -> None:
    s.check_no_visible_word(contract)
    s.check_no_style_or_script(contract)


def test_rendered_output_has_no_style_or_script() -> None:
    s.check_no_style_or_script(
        STEP_LIST,
        _steps([{"label": "a", "state": "done"}]),
        _rows([{"code": "A"}]),
        _cond([]),
    )


def test_the_script_holds_no_visible_word() -> None:
    s.check_script_has_no_word("form-parts.js")


@pytest.mark.parametrize("contract", [STEP_LIST, REPEATABLE_ROWS, FILTER_ADVANCED])
def test_classes_are_published_and_styled(contract) -> None:
    s.check_classes_published_and_styled(
        contract,
        form_parts_css("--dmui-"),
        ("dmui-step", "dmui-repeat", "dmui-date-range", "dmui-condition"),
    )


def test_styles_use_tokens_and_cover_touch_and_phone() -> None:
    s.check_css_rules(form_parts_css)
    assert "transition" not in form_parts_css("--dmui-")


def test_a_disclosure_is_closed_unless_opened_and_says_what_is_set() -> None:
    tpl = s.env().from_string(
        '{% from "dotmac_ui/components/form_fields.html" import disclosure %}'
        "{% call disclosure(label, note=note, open=opened, kind=kind) %}inside{% endcall %}"
    )
    shut = tpl.render(label="W-edit", note="W-<set>", opened=False, kind="column")
    assert '<details class="dmui-disclosure dmui-disclosure--column">' in shut
    assert "W-edit" in shut and "W-&lt;set&gt;" in shut and "inside" in shut
    opened = tpl.render(label="W-edit", note="", opened=True, kind="")
    assert '<details class="dmui-disclosure" open>' in opened
    assert "dmui-disclosure__note" not in opened


def test_rows_show_their_place_only_when_asked() -> None:
    tpl = s.env().from_string(
        '{% from "dotmac_ui/components/repeatable_rows.html" import repeatable_rows %}'
        '{% call(row, i) repeatable_rows("lines", [], words, numbered=numbered) %}{% endcall %}'
    )
    assert "dmui-repeat--numbered" in tpl.render(words=REP_W, numbered=True)
    assert "dmui-repeat--numbered" not in tpl.render(words=REP_W, numbered=False)
    css = form_parts_css("--dmui-")
    assert "counter(dmui-repeat-row)" in css


def test_a_quiet_title_is_kept_for_readers() -> None:
    tpl = s.env().from_string(
        '{% from "dotmac_ui/components/page_frame.html" import page_frame %}'
        "{{ page_frame(title, quiet_title=quiet) }}"
    )
    quiet = tpl.render(title="W-title", quiet=True)
    assert "dmui-page-frame__title--quiet" in quiet and ">W-title</h1>" in quiet
    assert "dmui-page-frame__title--quiet" not in tpl.render(title="t", quiet=False)
