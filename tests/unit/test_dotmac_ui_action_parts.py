"""Action parts (U3): action bar, row menu, confirmation, bulk bar, result list.

Drawing only. The compiled stylesheet is not regenerated here (U2's owner edits
build.py), so the styles are checked through ``actions_css`` directly.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import dotmac_ui
import pytest
from dotmac_ui._actions_css import actions_css
from dotmac_ui.action_parts import (
    ACTION_PARTS,
    ACTION_WORD_IDS,
    check_words,
    drawable_actions,
    read_action,
)
from dotmac_ui.tokens import TOKENS_BY_NAME
from jinja2 import Environment, FileSystemLoader, StrictUndefined

TEMPLATE = Path(dotmac_ui.template_dir()) / ACTION_PARTS.template
JS = Path(dotmac_ui.static_dir()) / "dotmac-ui" / "js" / "actions.js"
WORDS = {
    "cancel": "W-cancel",
    "confirm": "W-confirm",
    "more": "W-more",
    "selected": "{count} W-selected",
    "title": "{action} {target}",
    "target": "{count} {noun}",
}


def _env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(dotmac_ui.template_dir())),
        autoescape=True,
        undefined=StrictUndefined,
    )


def _macro(name: str):
    return getattr(_env().get_template(ACTION_PARTS.template).module, name)


def _action(**over):
    base = {
        "code": "close",
        "label": "L-close",
        "tone": "negative",
        "allowed": True,
        "confirm": "E-effect",
        "url": "/x/close",
        "confirm_url": "/x/close/confirm",
        "bulk": True,
    }
    base.update(over)
    return base


# ------------------------------------------------------------- reading by shape


def test_reads_a_mapping_and_an_object_alike() -> None:
    as_map = read_action(_action())
    as_obj = read_action(SimpleNamespace(**_action()))
    assert as_map == as_obj
    assert as_map.allowed and as_map.applies and as_map.bulk


def test_a_missing_permission_result_is_a_no() -> None:
    raw = _action()
    del raw["allowed"]
    assert read_action(raw).allowed is False
    assert drawable_actions([raw]) == ()


def test_malformed_declarations_are_refused() -> None:
    for bad in (
        _action(code="Bad Code"),
        _action(label=" "),
        _action(tone="purple"),
        _action(url="https://elsewhere"),
        _action(confirm_url=None),  # confirms but has no page for use without script
        _action(fields=({"name": "r", "label": "x", "kind": "script"},)),
    ):
        with pytest.raises(ValueError):
            read_action(bad)


def test_bulk_keeps_only_actions_declared_bulk() -> None:
    kept = drawable_actions([_action(), _action(code="solo", bulk=False)], bulk=True)
    assert [a.code for a in kept] == ["close"]


def test_words_must_all_be_declared() -> None:
    assert check_words(WORDS) is WORDS
    for gone in ACTION_WORD_IDS:
        with pytest.raises(ValueError):
            check_words({k: v for k, v in WORDS.items() if k != gone})
    with pytest.raises(ValueError):
        check_words({**WORDS, "selected": "no number"})


# --------------------------------------------------------------------- drawing


def _bar(actions, **over):
    args = {
        "actions": actions,
        "words": WORDS,
        "csrf_token": "tok",
        "subject": "S-record",
        "count_text": "C-one record",
        "record_ids": ("id-1",),
        "scope": "rec",
    }
    args.update(over)
    return _macro("action_bar")(**args)


def test_confirmation_names_record_effect_and_count_and_cancel_is_first() -> None:
    html = _macro("confirm_dialog")(
        _action(),
        WORDS,
        "tok",
        "S-record",
        3,
        "C-three records",
        ("a", "b", "c"),
        "dlg",
    )
    assert "S-record" in html and "E-effect" in html and "C-three records" in html
    assert 'data-count="3"' in html
    assert html.count('name="ids"') == 3 and 'name="csrf_token"' in html
    # Cancel precedes the confirm button and carries autofocus
    assert html.index("data-confirm-cancel") < html.index("data-confirm-submit")
    assert re.search(r"data-confirm-cancel autofocus", html)
    assert (
        'aria-labelledby="dlg-title"' in html
        and 'aria-describedby="dlg-effect"' in html
    )
    assert html.lstrip().startswith("<dialog")


def test_without_script_the_confirmation_is_a_normal_page() -> None:
    page = _macro("confirm_dialog")(
        _action(),
        WORDS,
        "tok",
        "S",
        1,
        "C",
        ("a",),
        "dlg",
        page=True,
        cancel_href="/back",
    )
    assert "<dialog" not in page and 'href="/back"' in page and 'method="post"' in page
    bar = _bar([_action()])
    # the opener is a link to that page, and the dialog is only an enhancement
    assert 'href="/x/close/confirm"' in bar and 'data-confirm-open="rec-close"' in bar


def test_an_action_without_permission_is_not_drawn() -> None:
    html = _bar(
        [
            _action(allowed=False),
            _action(code="ok", label="L-ok", confirm=None, allowed=True),
        ]
    )
    assert "L-close" not in html and "L-ok" in html


def test_an_action_that_does_not_apply_is_drawn_disabled_with_its_reason() -> None:
    html = _bar([_action(applies=False, reason="R-closed already")])
    assert "disabled" in html and "R-closed already" in html
    assert 'href="/x/close/confirm"' not in html and "<dialog" not in html


def test_a_plain_action_posts_with_csrf_and_sends_once() -> None:
    html = _bar([_action(confirm=None, confirm_url=None)])
    assert (
        'method="post"' in html and 'action="/x/close"' in html and "data-once" in html
    )
    assert 'name="csrf_token" value="tok"' in html


def test_tone_picks_a_class_and_an_unknown_tone_is_neutral() -> None:
    assert "dmui-action--negative" in _bar([_action(confirm=None, confirm_url=None)])
    raw = _action(tone="purple", confirm=None, confirm_url=None)
    assert "dmui-action--neutral" in _bar([raw])


def test_row_menu_is_a_details_with_a_named_trigger() -> None:
    html = _macro("row_menu")([_action()], WORDS, "tok", "S", "C", "id-9", "row-9")
    assert html.lstrip().startswith("<details") and "<summary" in html
    assert 'aria-label="W-more"' in html and 'data-confirm-open="row-9-close"' in html
    assert 'value="id-9"' in html


def test_bulk_bar_posts_to_the_preview_with_each_bulk_action() -> None:
    html = _macro("bulk_bar")(
        [_action(), _action(code="solo", label="L-solo", bulk=False)],
        WORDS,
        "tok",
        "bulk-1",
        "/x/preview",
        "T-none",
    )
    assert 'action="/x/preview"' in html and 'id="bulk-1"' in html
    assert 'value="close"' in html and 'value="solo"' not in html
    assert 'data-selected-template="{count} W-selected"' in html and "T-none" in html


def test_result_list_shows_each_record_with_outcome_and_reason() -> None:
    results = [
        {
            "label": "A",
            "outcome": "done",
            "outcome_label": "O-done",
            "reason": None,
            "href": "/a",
        },
        {
            "label": "B",
            "outcome": "refused",
            "outcome_label": "O-refused",
            "reason": "R-b",
            "href": None,
        },
        {
            "label": "C",
            "outcome": "changed",
            "outcome_label": "O-changed",
            "reason": None,
            "href": None,
        },
    ]
    html = _macro("result_list")(results, "Sum-3")
    assert "Sum-3" in html and "R-b" in html and 'href="/a"' in html
    assert (
        "dmui-status-badge--positive" in html and "dmui-status-badge--negative" in html
    )
    assert "dmui-status-badge--warning" in html


def test_output_is_escaped() -> None:
    html = _bar([_action(label="<b>x</b>", confirm=None, confirm_url=None)])
    assert "<b>x</b>" not in html and "&lt;b&gt;x&lt;/b&gt;" in html


# ----------------------------------------------------- no style, no fixed words


def test_templates_and_script_carry_no_inline_style_or_inline_script() -> None:
    src = TEMPLATE.read_text(encoding="utf-8")
    assert "style=" not in src and "<style" not in src and "<script" not in src
    for macro, kwargs in (
        (
            "action_bar",
            {
                "actions": [_action()],
                "words": WORDS,
                "csrf_token": "t",
                "subject": "s",
                "count_text": "c",
            },
        ),
    ):
        html = _macro(macro)(**kwargs)
        assert "style=" not in html and "<script" not in html


def test_the_template_types_no_visible_word() -> None:
    """Every visible text is an argument. Comments and tags are stripped first."""
    src = re.sub(r"\{#.*?#\}", "", TEMPLATE.read_text(encoding="utf-8"), flags=re.S)
    src = re.sub(r"\{%.*?%\}|\{\{.*?\}\}", "\x00", src, flags=re.S)
    text = re.sub(r"<[^>]*>", "\x00", src)
    words = [t.strip() for t in text.split("\x00") if re.search(r"[A-Za-z]", t)]
    assert words == [], words
    # words are not hidden in attributes or in macro arguments either
    attrs = re.findall(r'(?:aria-label|title|placeholder|alt)="([^"{]+)"', src)
    assert [a for a in attrs if re.search(r"[A-Za-z]", a)] == []
    assert not re.search(
        r"""(?:label|title|blank_label)\s*=\s*['"][A-Za-z]""",
        TEMPLATE.read_text(encoding="utf-8"),
    )


def test_the_script_holds_no_visible_word() -> None:
    src = JS.read_text(encoding="utf-8")
    strings = re.findall(r"'([^'\n]{2,})'", re.sub(r"//[^\n]*", "", src))
    sentences = [s for s in strings if re.search(r"[A-Z][a-z]+ [a-z]+", s)]
    assert sentences == []


# ------------------------------------------------------------------ the styles


def test_every_class_the_parts_use_is_published_and_styled() -> None:
    src = TEMPLATE.read_text(encoding="utf-8")
    used = {c for attr in re.findall(r'class="([^"{}]*)"', src) for c in attr.split()}
    used |= set(re.findall(r"dmui-[a-z0-9_-]+", src)) - {"dmui-action--"}
    used = {c for c in used if not c.endswith("--")}
    assert used <= ACTION_PARTS.classes, sorted(used - ACTION_PARTS.classes)
    css = actions_css("--dmui-")
    from dotmac_ui.components import component_classes

    styled = set(re.findall(r"\.([a-zA-Z_][\w-]*)", css)) | set(
        re.findall(
            r"\.([a-zA-Z_][\w-]*)",
            dotmac_ui.stylesheet_path().read_text(encoding="utf-8"),
        )
    )
    own = ACTION_PARTS.classes - component_classes() | {
        c
        for c in ACTION_PARTS.classes
        if c.startswith(
            (
                "dmui-action",
                "dmui-row-menu",
                "dmui-confirm",
                "dmui-bulk-bar",
                "dmui-result-list",
            )
        )
    }
    assert own <= styled, sorted(own - styled)


def test_styles_use_tokens_only_and_every_token_exists() -> None:
    css = actions_css("--dmui-")
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(", css)
    names = set(re.findall(r"var\(--dmui-([a-z0-9-]+)\)", css))
    assert names and names <= set(TOKENS_BY_NAME), sorted(names - set(TOKENS_BY_NAME))
    assert "$" not in css


def test_touch_phone_and_motion_rules_are_present() -> None:
    css = actions_css("--dmui-")
    assert "pointer: coarse" in css and "2.75rem" in css
    assert "max-width: 39.999rem" in css
    assert (
        "transition" not in css
    )  # nothing animates, so reduced motion has nothing to undo


def test_focus_is_not_removed() -> None:
    assert "outline: none" not in actions_css(
        "--dmui-"
    ) and "outline: 0" not in actions_css("--dmui-")


def test_an_action_names_its_record_noun_and_number() -> None:
    dialog = _macro("confirm_dialog")(
        _action(label="Close"),
        WORDS,
        "tok",
        "S",
        1,
        "C",
        ("a",),
        "dlg",
        target_text="account N-7",
    )
    assert dialog.count("Close account N-7") == 2  # title and the confirming button
    assert "W-confirm" not in dialog
    bulk = _macro("bulk_bar")(
        [_action(label="Close")], WORDS, "tok", "b", "/p", "T", "account", "accounts", 2
    )
    assert "Close 2 accounts" in bulk and 'data-label="Close"' in bulk
    assert 'data-noun="account"' in bulk and 'data-noun-plural="accounts"' in bulk
    one = _macro("bulk_bar")(
        [_action(label="Close")], WORDS, "tok", "b", "/p", "T", "account", "accounts", 1
    )
    assert "Close 1 account<" in one
    # without a declared target the label alone is drawn (nothing invented)
    bare = _macro("bulk_bar")([_action(label="Close")], WORDS, "tok", "b", "/p", "T")
    assert ">Close</button>" in bare


def test_title_and_target_words_need_their_placeholders() -> None:
    import pytest

    with pytest.raises(ValueError):
        check_words({**WORDS, "title": "no placeholders"})
    with pytest.raises(ValueError):
        check_words({**WORDS, "target": "{count} only"})


def test_post_forms_refuse_a_missing_csrf_token_and_confirmation_opener_is_get():
    import pytest
    from jinja2 import Environment, PackageLoader, UndefinedError

    env = Environment(loader=PackageLoader("dotmac_ui", "templates"), autoescape=True)
    macros = env.get_template("dotmac_ui/components/actions.html").module
    action = {"code": "x", "label": "X", "url": "/x", "confirm": False, "allowed": True}
    words = {"selected": "{count} selected"}
    ok = str(macros.bulk_bar([action], words, "tok", "bulk", "/p", "0"))
    assert 'name="csrf_token" value="tok"' in ok
    with pytest.raises(UndefinedError):
        str(macros.bulk_bar([action], words, "", "bulk", "/p", "0"))
    with pytest.raises(UndefinedError):
        str(macros.row_menu([action], words, "", "s", "1", "r1", "row"))
