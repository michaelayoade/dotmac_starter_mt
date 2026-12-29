"""The preformatted-text block and the sandboxed preview frame."""

from __future__ import annotations

import re

import dotmac_ui
from markupsafe import Markup

from tests.unit.dotmac_ui_part_support import (
    check_no_style_or_script,
    check_no_visible_word,
    macro,
)

_HOSTILE = '"></iframe></pre><script>alert(1)</script>'


def test_preview_frame_sandbox_is_empty_and_not_a_parameter() -> None:
    assert dotmac_ui.PREVIEW_FRAME.parameters == ("title", "document")
    for document in (_HOSTILE, Markup(_HOSTILE)):
        out = str(macro(dotmac_ui.PREVIEW_FRAME)("T", document))
        assert re.findall(r'sandbox="([^"]*)"', out) == [""]
        assert 'referrerpolicy="no-referrer"' in out
        assert "<script" not in out and out.count("</iframe>") == 1


def test_preformatted_text_escapes_even_values_marked_safe() -> None:
    block = macro(dotmac_ui.PREFORMATTED_TEXT)
    for value in (_HOSTILE, Markup(_HOSTILE)):
        for out in (block("L", value), block("L", lines=((value, value),))):
            assert "<script" not in str(out) and str(out).count("</pre>") == 1


def test_preformatted_text_keeps_line_breaks_and_shows_diff_marks() -> None:
    block = macro(dotmac_ui.PREFORMATTED_TEXT)
    assert ">one\ntwo</pre>" in str(block("L", "one\ntwo"))
    assert ">- old\n+ new\n</pre>" in str(
        block("L", lines=(("-", "old"), ("+", "new")))
    )


def test_blocks_carry_no_style_script_or_word() -> None:
    for contract, args in (
        (dotmac_ui.PREFORMATTED_TEXT, ("L", "t")),
        (dotmac_ui.PREVIEW_FRAME, ("T", "x")),
    ):
        check_no_style_or_script(contract, str(macro(contract)(*args)))
        check_no_visible_word(contract)
