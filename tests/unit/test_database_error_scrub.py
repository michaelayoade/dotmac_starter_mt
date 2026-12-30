"""The second net: text that already holds a database DETAIL line."""

from __future__ import annotations

import pytest
from dotmac_kernel.monitoring.redaction import scrub_text


@pytest.mark.parametrize(
    "said",
    [
        "refused\nDETAIL:  Failing row contains (1, canary-a\ncanary-b).",
        "Failing row contains (canary-a\ncanary-b, 2).",
        'Key (note)=(canary-a\ncanary-b) is not present in table "made_up".',
        "duplicate DETAIL:  Key (phone)=(x\ncanary-b) already exists.",
    ],
)
def test_a_value_on_a_second_line_goes_too(said: str) -> None:
    assert "canary" not in scrub_text(said)


def test_text_before_the_detail_stays() -> None:
    said = scrub_text("made_up refused: ck_made_up\nDETAIL:  canary\ncanary")
    assert said.startswith("made_up refused: ck_made_up")


def test_a_word_that_holds_detail_still_ends_at_its_line() -> None:
    assert scrub_text("BANK_DETAILS seen\nnext line").endswith("\nnext line")
