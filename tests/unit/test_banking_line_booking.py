"""Booking from a line: by a rule or to an account, by a person."""

from __future__ import annotations

from uuid import uuid4

from dotmac_banking import commands, matching
from dotmac_banking.money_checks import SUSPICIOUS_DAYS


def test_only_a_person_books_from_a_line() -> None:
    """Automation never books money: rules propose, a person presses."""
    assert commands.BOOK_AND_MATCH.person_only
    assert not hasattr(commands, "BOOK_BY_ITSELF")
    assert not hasattr(commands, "BY_ITSELF")
    assert not hasattr(matching, "book_clear_rules")


def test_a_booking_without_a_rule_is_still_one_from_the_line() -> None:
    value = commands.BookLine(uuid4(), None, ledger_account="x")
    assert commands._booked_as(value) == "account:x"
    assert commands._was_booked(commands._booked_as(value))
    assert commands._was_booked(f"rule:{uuid4()}")
    assert not commands._was_booked("abc")


def test_doubtful_matches_stay_listed_for_a_while() -> None:
    assert SUSPICIOUS_DAYS.default == 60
