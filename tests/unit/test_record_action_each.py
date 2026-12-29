"""A record kind's own action over ticked rows, one save each (not run)."""

from __future__ import annotations

from dotmac_kernel.lists import ActionSpec
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText


def test_the_word_each_reaches_the_list_action() -> None:
    word = LocalizedText("zz.void", "Void")
    held = action(
        "void",
        word,
        "zz.invoice.void",
        lambda ctx, record_id, values: None,
        confirm=word,
        works_out=lambda ctx, record_id, values: None,
        bulk="each",
    )
    made = ActionSpec("void", word, "zz.invoice.void", held.run, **held.spec)
    assert made.bulk == "each"
