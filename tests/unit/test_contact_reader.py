"""D-1146: a customer is found by a whole phone number or e-mail address."""

from __future__ import annotations

import pytest
from dotmac_party.reader import is_address, phone_forms


@pytest.mark.parametrize(
    "typed",
    [
        "08031234567",
        "0803 123 4567",
        "(0803) 123-4567",
        "+234 803 123 4567",
        "2348031234567",
        "002348031234567",
    ],
)
def test_every_way_of_typing_finds_every_way_of_keeping(typed: str) -> None:
    assert {"08031234567", "+2348031234567", "2348031234567"} <= phone_forms(
        typed, "234", "0"
    )


def test_without_a_country_code_none_is_guessed() -> None:
    forms = phone_forms("0803 123 4567", "", "0")
    assert "08031234567" in forms
    assert not any("2348031234567" in one for one in forms)


@pytest.mark.parametrize(
    ("words", "kind"),
    [
        ("ada@example.com", "email"),
        ("0803 123 4567", "phone"),
        ("+2348031234567", "phone"),
        ("ada@", ""),
        ("C-000123", ""),
        ("12345", ""),
        ("Ada Obi", ""),
    ],
)
def test_only_a_whole_number_or_address_is_searched(words: str, kind: str) -> None:
    assert is_address(words) == kind
