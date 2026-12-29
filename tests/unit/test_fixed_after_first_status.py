"""A record's fields are fixed outside its first status (D-342). Not yet run."""

from __future__ import annotations

from dotmac_kernel.doctype import action, steps

_POST = action("post", "Post", right="m.post", from_states=("draft",), to="posted")


def test_fields_are_fixed_outside_the_first_status() -> None:
    life = steps("status", start="draft", actions=(_POST,))
    assert life.is_open("title", "draft")
    assert not life.is_open("title", "posted")


def test_a_kind_names_what_stays_open_and_when() -> None:
    life = steps("status", start="draft", actions=(_POST,), open={"note": ("posted",)})
    assert life.is_open("note", "posted")
    assert not life.is_open("title", "posted")


def test_every_field_and_every_status_are_said_with_a_star() -> None:
    life = steps("status", start="draft", actions=(_POST,), open={"*": ("*",)})
    assert life.is_open("title", "posted")


def test_lines_stay_open_only_when_named() -> None:
    life = steps("status", start="draft", actions=(_POST,), open={"*": ("*",)})
    assert not life.lines_open("row", "posted")
    named = steps(
        "status", start="draft", actions=(_POST,), open={"lines:row": ("posted",)}
    )
    assert named.lines_open("row", "posted")
