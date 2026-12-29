"""One action's form at a time, what it will do beside it, and labels in cards."""

from __future__ import annotations

import pytest
from dotmac_ui.components import CHANGE_PREVIEW
from dotmac_ui.navigation import NavEntry, Workspace, build_menu

from tests.unit import dotmac_ui_part_support as s

ACTIONS = (
    '{% from "dotmac_ui/components/actions.html" import action_section, row_menu %}'
)
FIELDS = (
    '{% from "dotmac_ui/components/form_fields.html" import text_field, '
    "field_message, shown_when %}"
)


def _draw(source: str, **values: object) -> str:
    return s.env().from_string(source).render(**values)


def test_the_sections_of_one_group_close_each_other() -> None:
    page = _draw(
        ACTIONS + '{% call action_section("a", "<A>", "one") %}first{% endcall %}'
        '{% call action_section("b", "B", "one", open=true) %}second{% endcall %}'
    )
    # The browser keeps one open of the <details> with the same name: no script.
    assert page.count('name="one"') == 2
    assert 'id="one-a" name="one">' in page
    assert 'id="one-b" name="one" open>' in page
    assert "&lt;A&gt;" in page


def test_a_menu_item_can_open_the_side_panel_and_stays_a_link() -> None:
    item = {
        "code": "edit",
        "label": "Edit",
        "tone": "neutral",
        "allowed": True,
        "page": True,
        "confirm_url": "/x?open=edit",
        "peek": "edit:1",
    }
    words = {"more": "More", "cancel": "C", "confirm": "Y"}
    source = ACTIONS + '{{ row_menu([item], words, "t", "s", "", "1", "r1") }}'
    page = _draw(source, item=item, words=words)
    assert 'href="/x?open=edit" hx-boost="false" data-peek="edit:1"' in page
    assert "data-peek" not in _draw(source, item={**item, "peek": ""}, words=words)


def test_the_preview_sits_in_its_own_place_beside_the_fields() -> None:
    page = _draw(
        '{% from "dotmac_ui/components/change_preview.html" import change_preview, '
        "edit_beside %}"
        '{% call edit_beside("p", change_preview(facts)) %}F{% endcall %}',
        facts=[
            {"label": "Current", "text": "<1>"},
            {"label": "New", "text": "2", "new": True},
            {"label": "From", "text": None},
        ],
    )
    assert 'id="p" aria-live="polite"' in page
    assert "&lt;1&gt;" in page and "—" in page
    assert page.count("dmui-change-preview__row--new") == 1
    for name in CHANGE_PREVIEW.classes:
        assert name in page


def test_a_field_keeps_the_place_of_a_message_that_comes_while_typing() -> None:
    live = _draw(FIELDS + '{{ text_field("n", "N", live=true) }}')
    assert 'aria-describedby="f-n-error"' in live and "aria-invalid" not in live
    assert 'id="f-n-error" role="alert"></p>' in live
    refused = _draw(FIELDS + '{{ text_field("n", "N", error="No", live=true) }}')
    assert 'aria-invalid="true"' in refused and ">No</p>" in refused
    assert refused.count('id="f-n-error"') == 1
    assert "f-n-error" not in _draw(FIELDS + '{{ text_field("n", "N") }}')
    swapped = _draw(FIELDS + '{{ field_message("n", "<No>", swap=true) }}')
    assert 'hx-swap-oob="true"' in swapped and "&lt;No&gt;" in swapped


def test_fields_of_a_choice_show_without_script() -> None:
    page = _draw(FIELDS + '{% call shown_when(["a", "b=1"]) %}F{% endcall %}')
    assert 'data-shown-when="a b=1"' in page and "hidden" not in page


def test_a_cell_carries_its_heading_for_the_cards() -> None:
    page = _draw(
        '{% from "dotmac_ui/components/data_table.html" import data_cell %}'
        '{% call data_cell("nowrap", "Last <used>") %}x{% endcall %}'
        "{% call data_cell() %}y{% endcall %}"
    )
    assert page.count("data-label") == 1
    assert 'data-label="Last &lt;used&gt;"' in page


# ── The menu ────────────────────────────────────────────────────────────────


def _codes(*entries: NavEntry) -> list[tuple[str, bool]]:
    view = build_menu(
        [Workspace("w", "Work", "home")], {e.code: "w" for e in entries}, entries, "/"
    )
    return [(e.code, e.beneath) for w in view.workspaces for e in w.entries]


def test_an_entry_sits_right_beneath_its_parent_or_stands_alone() -> None:
    parent = NavEntry("settings", "Settings", "/s", order=1)
    other = NavEntry("other", "Other", "/o", order=2)
    child = NavEntry("numbers", "Numbers", "/s/n", order=9, parent="settings")
    assert _codes(parent, other, child) == [
        ("settings", False),
        ("numbers", True),
        ("other", False),
    ]
    assert _codes(other, child) == [("other", False), ("numbers", False)]
    with pytest.raises(ValueError, match="beneath itself"):
        NavEntry("a", "A", "/", parent="a")
