"""Unsaved-changes guard (U7 item 5): opt-in, no words, nothing stored."""

from __future__ import annotations

import re

from dotmac_ui.guard_parts import EVENT_NAME, GUARD_ATTRIBUTE, IGNORE_ATTRIBUTE

from tests.unit import dotmac_ui_part_support as s


def test_the_names_match_the_script() -> None:
    src = s.script_path("unsaved-guard.js").read_text(encoding="utf-8")
    assert GUARD_ATTRIBUTE in src and IGNORE_ATTRIBUTE in src and EVENT_NAME in src


def test_the_script_holds_no_visible_word() -> None:
    s.check_script_has_no_word("unsaved-guard.js")


def test_nothing_is_stored() -> None:
    src = s.script_path("unsaved-guard.js").read_text(encoding="utf-8")
    assert not re.search(r"localStorage|sessionStorage|indexedDB|document\.cookie", src)


def test_the_browser_confirms_and_the_guard_is_per_form() -> None:
    src = s.script_path("unsaved-guard.js").read_text(encoding="utf-8")
    assert "beforeunload" in src and "form[data-unsaved-guard]" in src
    assert "confirm(" not in src and "alert(" not in src
