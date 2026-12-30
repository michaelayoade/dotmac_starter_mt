"""One form for a phone number and an e-mail address."""

from __future__ import annotations

import pytest
from dotmac_kernel.field_cleaning import clean_email, clean_phone
from dotmac_kernel.phone_numbers import international


def test_an_email_is_trimmed_and_in_small_letters() -> None:
    assert clean_email("  A.Person@Example.COM ") == "a.person@example.com"


def test_a_phone_keeps_its_digits_and_a_given_country_sign() -> None:
    assert clean_phone("+000 (000) 000-0001") == "+0000000000001"
    assert clean_phone("000 000 0002") == "0000000002"


@pytest.mark.parametrize("value", ["", "abc", "12", "a@b", "a b@example.com"])
def test_what_is_neither_is_refused(value: str) -> None:
    with pytest.raises(ValueError):
        clean_email(value)
    with pytest.raises(ValueError):
        clean_phone(value)


def test_a_number_without_a_country_takes_the_companys() -> None:
    assert international("000000001", "999", "0") == "+99900000001"
    assert international("+888000000001", "999", "0") == "+888000000001"
    assert international("00888000000001", "999", "0") == "+888000000001"
    with pytest.raises(ValueError):
        international("000000001", "", "0")
