"""A field with its own right is narrowed on every road."""

import pytest
from dotmac_kernel.doctype import KindError, restricted, text


def test_a_field_with_a_right_keeps_what_was_said_of_it() -> None:
    column = restricted(text("Margin", 40), "shop.margins.see")
    said = next(iter(column.column.info.values()))
    assert (said.label, said.right) == ("Margin", "shop.margins.see")


def test_a_field_right_names_a_right() -> None:
    with pytest.raises(KindError):
        restricted(text("Margin", 40), "")
