# ruff: noqa: E501
"""Settings parts and brand mark (B3): frame, fields, logo slot. Drawing only.

The compiled stylesheet is not regenerated here (U2's owner edits build.py), so
styles are checked through ``settings_css`` directly.
"""

from __future__ import annotations

import re
from pathlib import Path

import dotmac_ui
import pytest
from dotmac_ui._settings_css import settings_css
from dotmac_ui.a11y import (
    NON_TEXT_CONTRAST_MINIMUM,
    TEXT_CONTRAST_MINIMUM,
    token_contrast,
)
from dotmac_ui.components import FORM_FIELDS
from dotmac_ui.settings_parts import (
    BRAND_MARK,
    SETTINGS_FRAME,
    SETTINGS_WORD_IDS,
    check_words,
    valid_color,
    visible_groups,
)
from dotmac_ui.tokens import TOKENS_BY_NAME
from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROOT = Path(dotmac_ui.template_dir())
JS = Path(dotmac_ui.static_dir()) / "dotmac-ui" / "js" / "settings.js"
WORDS = {w: f"W-{w}" for w in SETTINGS_WORD_IDS}


def _module(contract):
    env = Environment(
        loader=FileSystemLoader(str(ROOT)), autoescape=True, undefined=StrictUndefined
    )
    return env.get_template(contract.template).module


def _frame(groups, filters=(), **kw):
    m = _module(SETTINGS_FRAME)
    return m.settings_frame(groups, "/s/search", kw.get("query", ""), filters, WORDS)


GROUPS = [
    {
        "label": "G-one",
        "pages": [
            {"label": "P-a", "href": "/s/a", "active": True},
            {"label": "P-b", "href": "/s/b", "active": False},
        ],
    },
    {"label": "G-empty", "pages": []},
]


# -------------------------------------------------------------------- reading


def test_words_must_all_be_declared() -> None:
    assert check_words(WORDS) is WORDS
    for gone in SETTINGS_WORD_IDS:
        with pytest.raises(ValueError):
            check_words({k: v for k, v in WORDS.items() if k != gone})


def test_visible_groups_keep_only_pages_the_person_may_open() -> None:
    raw = [
        {
            "label": "A",
            "pages": [
                {"label": "x", "href": "/x", "allowed": True, "active": True},
                {"label": "y", "href": "/y", "allowed": False},
            ],
        },
        {
            "label": "B",
            "pages": [{"label": "z", "href": "/z"}],
        },  # no permission result: a no
    ]
    shown = visible_groups(raw)
    assert [g["label"] for g in shown] == ["A"]
    assert [p["label"] for p in shown[0]["pages"]] == ["x"] and shown[0][
        "active"
    ] is True


@pytest.mark.parametrize("value", ["#00ff00", "#ABCDEF"])
def test_good_colours(value: str) -> None:
    assert valid_color(value)


@pytest.mark.parametrize(
    "value", ["red", "#fff", "#12345g", "00ff00", "#00ff00;x", "", None]
)
def test_bad_colours(value) -> None:
    assert not valid_color(value)


# -------------------------------------------------------------------- the frame


def test_frame_has_search_groups_and_works_without_script() -> None:
    html = _frame(GROUPS, query="abc") + ""
    assert 'method="get" action="/s/search"' in html and 'value="abc"' in html
    assert 'aria-label="W-search"' in html and "W-search_submit" in html
    assert (
        "<details" in html
        and "G-one" in html
        and "P-a" in html
        and 'aria-current="page"' in html
    )
    assert "G-empty" not in html  # a group with no page is not drawn
    assert "<script" not in html and "style=" not in html


def test_filters_are_plain_links_with_counts() -> None:
    filters = [
        {"label": "F-changed", "href": "?f=changed", "active": True, "count": 3},
        {"label": "F-inh", "href": "?f=inherited", "active": False},
    ]
    html = _frame(GROUPS, filters)
    assert (
        'href="?f=changed"' in html and 'aria-current="true"' in html and ">3<" in html
    )
    assert 'aria-label="W-filters"' in html


def test_advanced_section_is_a_closed_details_unless_opened() -> None:
    m = _module(SETTINGS_FRAME)
    assert m.settings_advanced  # the macro exists; it needs a caller body
    env = Environment(
        loader=FileSystemLoader(str(ROOT)), autoescape=True, undefined=StrictUndefined
    )
    tpl = env.from_string(
        '{% from "dotmac_ui/components/settings_parts.html" import settings_advanced %}{% call settings_advanced(words, open) %}BODY{% endcall %}'
    )
    shut = tpl.render(words=WORDS, open=False)
    opened = tpl.render(words=WORDS, open=True)
    assert (
        "<details" in shut
        and " open" not in shut
        and "W-advanced" in shut
        and "BODY" in shut
    )
    assert " open" in opened


def test_field_notes_show_state_hint_and_the_controlling_setting_as_a_link() -> None:
    m = _module(SETTINGS_FRAME)
    html = m.field_notes(
        "S-changed", "info", "H-hint", "O-auto closing: off", "/s/auto"
    )
    assert (
        "S-changed" in html
        and "H-hint" in html
        and 'href="/s/auto"' in html
        and "O-auto closing: off" in html
    )
    assert m.field_notes().strip() == ""


# ----------------------------------------------------------------------- fields


def test_colour_field_posts_the_picker_and_the_typed_box_is_script_only() -> None:
    m = _module(SETTINGS_FRAME)
    html = m.color_field("brand_color", "L-colour", "#336699", None, False, WORDS)
    assert (
        'type="color"' in html
        and 'name="brand_color"' in html
        and 'value="#336699"' in html
    )
    # the text box has no name, so only the picker posts; it stays hidden without script
    text = re.search(r"<input[^>]*data-color-text[^>]*>", html).group(0)
    assert "name=" not in text and " hidden" in text and "pattern=" in text
    empty = m.color_field("c", "L", "", None, False, WORDS)
    # no literal colour: the browser shows black for a colour input with no value
    assert " value=" not in re.search(r'<input[^>]*type="color"[^>]*>', empty)[0]


def test_colour_field_marks_an_error_and_disabled() -> None:
    m = _module(SETTINGS_FRAME)
    html = m.color_field("c", "L", "#112233", "E-bad", True, WORDS)
    assert 'aria-invalid="true"' in html and "E-bad" in html and "disabled" in html


def test_image_field_shows_current_image_and_a_remove_tick() -> None:
    m = _module(SETTINGS_FRAME)
    html = m.image_field(
        "logo",
        "L-logo",
        "/branding/logo",
        "A-logo",
        "image/png,image/jpeg",
        2097152,
        "T-too big",
        None,
        False,
        WORDS,
    )
    assert 'type="file"' in html and 'accept="image/png,image/jpeg"' in html
    assert 'src="/branding/logo"' in html and 'alt="A-logo"' in html
    assert 'name="logo_remove"' in html and "W-remove" in html
    assert "W-replace" in html and "W-none" in html and "W-choose" not in html
    assert 'class="dmui-button" for="f-logo-remove"' in html
    assert "dmui-image-field__current--dark" not in html
    assert 'data-max-bytes="2097152"' in html and 'data-too-large="T-too big"' in html
    none = m.image_field("logo", "L", None, "", "", 0, "", None, False, WORDS)
    assert "logo_remove" not in none and "<img" not in none
    assert "W-choose" in none and "W-replace" not in none
    dark = m.image_field("l", "L", "/x", "A", "", 0, "", None, False, WORDS, True)
    assert "dmui-image-field__current--dark" in dark
    # the real input is kept (visually hidden, still focusable) and described by the name
    assert 'class="dmui-image-field__input"' in dark
    assert 'aria-describedby="f-l-file"' in dark and 'id="f-l-file"' in dark


def test_choice_field_is_a_plain_select_with_a_script_only_filter() -> None:
    m = _module(SETTINGS_FRAME)
    html = m.choice_field(
        "tz", "L-zone", [("a", "A-1"), ("b", "B-2")], "b", None, False, WORDS
    )
    assert "<select" in html and 'value="b" selected' in html
    flt = re.search(r"<input[^>]*data-choice-filter[^>]*>", html).group(0)
    assert (
        " hidden" in flt
        and 'placeholder="W-narrow"' in flt
        and "name=" not in flt
        and '<datalist id="f-tz-list">' in html
    )


def test_field_output_is_escaped() -> None:
    m = _module(SETTINGS_FRAME)
    html = m.choice_field("x", "<b>L</b>", [("a", "<i>o</i>")], "", None, False, WORDS)
    assert "<b>L</b>" not in html and "<i>o</i>" not in html


# --------------------------------------------------------------------- brand mark


def test_brand_mark_with_both_logos_names_them_by_the_product_name() -> None:
    m = _module(BRAND_MARK)
    html = m.brand_mark(
        {
            "name": "N-product",
            "logo_url": "/branding/logo",
            "logo_dark_url": "/branding/logo-dark",
        }
    )
    assert html.count("<img") == 2 and html.count('alt="N-product"') == 2
    assert "dmui-brand-mark__logo--dark" in html and "data-brand-name hidden" in html


def test_brand_mark_without_a_dark_logo_has_one_image() -> None:
    m = _module(BRAND_MARK)
    html = m.brand_mark({"name": "N", "logo_url": "/l", "logo_dark_url": None})
    assert html.count("<img") == 1


def test_brand_mark_without_a_logo_is_the_name() -> None:
    m = _module(BRAND_MARK)
    html = m.brand_mark({"name": "N-product", "logo_url": None})
    assert "<img" not in html and "N-product" in html


def test_brand_mark_escapes_the_name_and_address() -> None:
    m = _module(BRAND_MARK)
    html = m.brand_mark({"name": '"><script>x</script>', "logo_url": '/x" onerror="y'})
    assert "<script>" not in html and 'onerror="y' not in html


def test_dark_mode_swaps_the_logo_and_keeps_light_when_there_is_no_dark_one() -> None:
    css = settings_css("--dmui-")
    assert (
        '[data-dmui-theme="dark"] .dmui-brand-mark__logo--dark { display: block; }'
        in css
    )
    assert (
        ":has(.dmui-brand-mark__logo--dark) .dmui-brand-mark__logo--light { display: none; }"
        in css
    )


# ------------------------------------------------------- no style, no fixed words


@pytest.mark.parametrize("name", ["settings_parts.html", "brand_mark.html"])
def test_templates_carry_no_inline_style_or_script(name: str) -> None:
    src = (ROOT / "dotmac_ui/components" / name).read_text(encoding="utf-8")
    assert "style=" not in src and "<style" not in src and "<script" not in src


@pytest.mark.parametrize("name", ["settings_parts.html", "brand_mark.html"])
def test_templates_type_no_visible_word(name: str) -> None:
    src = re.sub(
        r"\{#.*?#\}",
        "",
        (ROOT / "dotmac_ui/components" / name).read_text(encoding="utf-8"),
        flags=re.S,
    )
    src = re.sub(r"\{%.*?%\}|\{\{.*?\}\}", "\x00", src, flags=re.S)
    text = re.sub(r"<[^>]*>", "\x00", src)
    assert [t for t in text.split("\x00") if re.search(r"[A-Za-z]", t.strip())] == []
    attrs = re.findall(r'(?:aria-label|title|placeholder|alt)="([^"{]+)"', src)
    assert [a for a in attrs if re.search(r"[A-Za-z]", a)] == []


def test_the_script_holds_no_visible_word() -> None:
    src = re.sub(r"//[^\n]*", "", JS.read_text(encoding="utf-8"))
    strings = re.findall(r"'([^'\n]{2,})'", src)
    assert [s for s in strings if re.search(r"[A-Z][a-z]+ [a-z]+", s)] == []


# ---------------------------------------------------------------------- the styles


def test_every_class_used_is_declared_and_styled() -> None:
    css = settings_css("--dmui-")
    from dotmac_ui.components import component_classes

    existing = set(
        re.findall(
            r"\.([a-zA-Z_][\w-]*)",
            dotmac_ui.stylesheet_path().read_text(encoding="utf-8"),
        )
    )
    styled = set(re.findall(r"\.([a-zA-Z_][\w-]*)", css)) | existing
    for contract in (SETTINGS_FRAME, BRAND_MARK):
        src = (ROOT / contract.template).read_text(encoding="utf-8")
        used = {
            c for attr in re.findall(r'class="([^"{}]*)"', src) for c in attr.split()
        }
        assert used <= contract.classes, sorted(used - contract.classes)
        own = {
            c
            for c in contract.classes
            if c not in component_classes()
            or c.startswith(
                (
                    "dmui-settings",
                    "dmui-brand",
                    "dmui-color",
                    "dmui-image",
                    "dmui-choice",
                    "dmui-field-notes",
                )
            )
        }
        assert own <= styled, sorted(own - styled)


def test_styles_use_tokens_only_and_every_token_exists() -> None:
    css = settings_css("--dmui-")
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", css)
    names = set(re.findall(r"var\(--dmui-([a-z0-9-]+)\)", css))
    assert names and names <= set(TOKENS_BY_NAME), sorted(names - set(TOKENS_BY_NAME))
    assert "$" not in css and "@@" not in css


def test_touch_phone_and_focus_rules() -> None:
    css = settings_css("--dmui-")
    assert (
        "pointer: coarse" in css and "2.75rem" in css and "max-width: 47.999rem" in css
    )
    assert "outline: none" not in css and "outline: 0" not in css


@pytest.mark.parametrize("mode", ["light", "dark"])
def test_text_and_controls_meet_contrast_in_light_and_dark(mode: str) -> None:
    text_pairs = [
        ("text-primary", "surface-primary"),
        ("text-secondary", "surface-primary"),
        ("text-primary", "surface-secondary"),
        ("text-muted", "surface-primary"),
        ("action-primary-on", "action-primary-default"),
    ]
    for fg, bg in text_pairs:
        assert token_contrast(fg, bg, mode) >= TEXT_CONTRAST_MINIMUM, (fg, bg, mode)
    # the colour picker's frame and the active-page marker must be seen against the surface
    for fg, bg in [
        ("border-strong", "surface-primary"),
        ("action-primary-default", "surface-primary"),
    ]:
        assert token_contrast(fg, bg, mode) >= NON_TEXT_CONTRAST_MINIMUM, (fg, bg, mode)


def test_brand_mark_names_its_place_and_keeps_a_hidden_name_for_small_logos() -> None:
    m = _module(BRAND_MARK)
    brand = {"name": "N-product", "logo_url": "/l"}
    assert "dmui-brand-mark--shell" in m.brand_mark(brand)
    assert "dmui-brand-mark--signin" in m.brand_mark(brand, "signin")
    assert "dmui-brand-mark--shell" in m.brand_mark(brand, "elsewhere")
    html = m.brand_mark(brand, "shell", 20)
    assert 'data-min-height="20"' in html and "data-brand-name hidden" in html


def test_form_actions_can_be_a_sticky_bar_and_form_cards_are_a_grid_variant() -> None:
    fields = _module(FORM_FIELDS)
    assert "dmui-form-actions--sticky" in fields.form_actions("S", sticky=True)
    assert "--sticky" not in fields.form_actions("S")
    figures = (
        Environment(
            loader=FileSystemLoader(str(ROOT)),
            autoescape=True,
            undefined=StrictUndefined,
        )
        .get_template("dotmac_ui/components/figures.html")
        .module
    )
    assert "dmui-layout-grid--form" in figures.layout_grid("form")


def test_a_group_of_one_page_is_the_page_itself_with_no_second_level() -> None:
    html = str(
        _frame(
            [
                {
                    "label": "Solo",
                    "count": 4,
                    "pages": [
                        {"label": "Solo page", "href": "/s/solo", "active": True}
                    ],
                },
                *GROUPS,
            ]
        )
    )
    solo = html[html.index('<ul class="dmui-settings__pages">') :]
    assert 'href="/s/solo"' in solo and 'aria-current="page"' in solo
    assert ">Solo <" in solo and "Solo page" not in html  # named once, as the group
    assert html.count('<details class="dmui-settings__group"') == 1  # only G-one
    assert 'dmui-settings__filter-count">4<' in html


def test_the_jump_menu_summary_names_the_open_page() -> None:
    html = str(
        _frame(
            [
                {
                    "label": "Solo",
                    "pages": [{"label": "Only", "href": "/o", "active": True}],
                },
                {"label": "G", "pages": [{"label": "P", "href": "/p"}] * 2},
            ]
        )
    )
    assert 'jump-title">Solo<' in html
    two = str(_frame(GROUPS))
    assert 'jump-title">P-a<' in two
