"""A label turned into text is its words. Written new, not run."""

from __future__ import annotations

from dotmac_kernel.web_surfaces import LocalizedText


def test_a_label_prints_its_words() -> None:
    word = LocalizedText("demo.too_late", "The time to send this has passed")
    assert str(word) == "The time to send this has passed"
    assert f"{word}" == "The time to send this has passed"
    assert "demo.too_late" in repr(word)
