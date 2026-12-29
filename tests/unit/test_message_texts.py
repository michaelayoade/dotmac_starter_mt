"""A module's starting message text. Written new; not run."""

from __future__ import annotations

import pytest
from dotmac_kernel.message_texts import MessageText


def test_the_fields_are_what_the_text_puts_in() -> None:
    text = MessageText("m.n", "Invoice {invoice}", "You owe {owed}. {invoice}")
    assert text.fields == {"invoice", "owed"}


@pytest.mark.parametrize("body", ["", "Code {{code}}", "Your {password} is here"])
def test_a_text_that_cannot_be_sent_safely_is_refused(body: str) -> None:
    with pytest.raises(ValueError):
        MessageText("m.n", "Subject", body)
