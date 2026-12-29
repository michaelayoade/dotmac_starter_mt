"""The shared file field: a labelled file input, drawn like the other fields."""

from __future__ import annotations

import re

import dotmac_ui
from dotmac_ui.components import FORM_FIELDS, SETTINGS_FRAME
from jinja2 import Environment, FileSystemLoader, StrictUndefined

WORDS = {"choose": "C", "replace": "R", "none": "N", "remove": "X"}


def _module(contract):
    env = Environment(
        loader=FileSystemLoader(str(dotmac_ui.template_dir())),
        autoescape=True,
        undefined=StrictUndefined,
    )
    return env.get_template(contract.template).module


def _field(*args, **kwargs) -> str:
    return str(_module(FORM_FIELDS).file_field(*args, **kwargs))


def _input(html: str) -> str:
    found = re.findall(r"<input[^>]*>", html)
    assert len(found) == 1
    return found[0]


def test_it_is_declared() -> None:
    assert "file_field" in FORM_FIELDS.extra_macros


def test_a_real_label_names_a_native_file_input() -> None:
    html = _field("upload", "L-file")
    assert '<label class="dmui-field__label" for="f-upload">L-file</label>' in html
    assert _input(html) == (
        '<input class="dmui-field__control" id="f-upload" name="upload" type="file">'
    )


def test_the_caller_chooses_id_types_required_and_disabled() -> None:
    html = _field(
        "upload", "L", id="x", accept=".csv,.xlsx", required=True, disabled=True
    )
    tag = _input(html)
    assert 'for="x"' in html and 'id="x"' in tag and 'name="upload"' in tag
    assert 'accept=".csv,.xlsx"' in tag
    assert " required" in tag and " disabled" in tag


def test_a_hint_describes_the_input_without_marking_it_wrong() -> None:
    html = _field("u", "L", hint="H-up to 5 MB")
    assert 'aria-describedby="f-u-hint"' in _input(html)
    assert 'id="f-u-hint">H-up to 5 MB<' in html
    assert "aria-invalid" not in html and "dmui-field__error" not in html


def test_an_error_marks_the_input_and_is_tied_to_it() -> None:
    html = _field("u", "L", id="x", error="E-wrong type")
    tag = _input(html)
    assert 'aria-invalid="true"' in tag and 'aria-describedby="x-error"' in tag
    assert '<p class="dmui-field__error" id="x-error">E-wrong type</p>' in html


def test_hint_and_error_are_both_read() -> None:
    html = _field("u", "L", hint="H", error="E")
    assert 'aria-describedby="f-u-hint f-u-error"' in _input(html)


def test_keyboard_reaches_it_and_nothing_else_is_added() -> None:
    html = _field("u", "L")
    for extra in ("tabindex", "hidden", "data-", "style=", "<img", "<button"):
        assert extra not in html
    # the only text drawn is what the caller passed
    assert re.sub(r"<[^>]*>", "", html).split() == ["L"]


def test_caller_text_is_escaped() -> None:
    html = _field(
        'n"<', "<b>L</b>", id='x"<', accept='"><i>', hint="<i>h</i>", error="<i>e</i>"
    )
    tag = _input(html)
    assert 'id="x&#34;&lt;" name="n&#34;&lt;"' in tag
    assert 'accept="&#34;&gt;&lt;i&gt;"' in tag
    for text in (
        "&lt;b&gt;L&lt;/b&gt;",
        "&lt;i&gt;h&lt;/i&gt;",
        "&lt;i&gt;e&lt;/i&gt;",
    ):
        assert text in html
    assert "<b>" not in html and "<i>" not in html


def test_the_image_field_draws_exactly_what_it_drew_before() -> None:
    m = _module(SETTINGS_FRAME)
    full = m.image_field("logo", "L", "/x", "A", "image/png", 9, "T", "E", True, WORDS)
    assert str(full) == (
        '<div class="dmui-field dmui-image-field" data-image-field '
        'data-max-bytes="9" data-too-large="T">\n'
        '<label class="dmui-field__label" for="f-logo">L</label>\n'
        '<div class="dmui-image-field__current">'
        '<img class="dmui-image-field__image" src="/x" alt="A" '
        "data-image-current></div>\n"
        '<div class="dmui-image-field__row">\n'
        '<input class="dmui-image-field__input" id="f-logo" name="logo" '
        'type="file" accept="image/png" disabled '
        'aria-describedby="f-logo-file f-logo-error" aria-invalid="true" '
        "data-image-input>\n"
        '<label class="dmui-button" for="f-logo">R</label>\n'
        '<span class="dmui-image-field__name" id="f-logo-file" data-image-name '
        'data-none="N">N</span>\n'
        '<input class="dmui-image-field__input" id="f-logo-remove" '
        'name="logo_remove" type="checkbox" value="true" disabled>\n'
        '<label class="dmui-button" for="f-logo-remove">X</label>\n'
        "</div>\n"
        '<p class="dmui-field__error" id="f-logo-client" role="alert" '
        "data-image-error hidden></p>"
        '<p class="dmui-field__error" id="f-logo-error">E</p>\n'
        "</div>"
    )
    bare = m.image_field("logo", "L", None, "", "", 0, "", None, False, WORDS)
    assert (
        '<input class="dmui-image-field__input" id="f-logo" name="logo" '
        'type="file" aria-describedby="f-logo-file" data-image-input>\n'
    ) in str(bare)
