"""Extra use is worked out once a month is over, above allowance and top-ups."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from dotmac_usage_rating.periods import (
    GIGABYTE,
    _priced_from,
    closed,
    extra_gigabytes,
    month_of,
)
from dotmac_usage_rating.settings import (
    CHARGE_FROM,
    CHARGE_USAGE,
    SETTING_KEYS,
)

_GB = int(GIGABYTE)
_ZONE = ZoneInfo("UTC")


def test_a_price_dated_the_first_counts_east_of_greenwich() -> None:
    zone = ZoneInfo("Africa/Lagos")
    first = date(2030, 6, 1)
    # typed as the day, held as the company's own midnight
    rule = SimpleNamespace(effective_from=datetime(2030, 6, 1, tzinfo=zone))
    assert _priced_from(rule, first, zone) == datetime(2030, 5, 31, 23, tzinfo=UTC)
    # held as midnight in Greenwich (an earlier row): stamped where it begins
    rule.effective_from = datetime(2030, 6, 1, tzinfo=UTC)
    assert _priced_from(rule, first, zone) == datetime(2030, 6, 1, tzinfo=UTC)


def test_charging_starts_closed() -> None:
    assert CHARGE_USAGE.default is False
    assert CHARGE_FROM.default == ""


def test_a_month_is_not_closed_before_its_grace_has_passed() -> None:
    _, last = month_of(date(2030, 2, 10))
    assert last == date(2030, 2, 28)
    assert not closed(last, datetime(2030, 3, 3, tzinfo=UTC), _ZONE, 3)
    assert closed(last, datetime(2030, 3, 4, tzinfo=UTC), _ZONE, 3)


def test_only_use_above_allowance_and_top_ups_counts_up_to_the_cap() -> None:
    assert extra_gigabytes(
        9 * _GB, included=10 * _GB, topped=0, most_extra=None
    ) == Decimal(0)
    assert extra_gigabytes(
        25 * _GB, included=10 * _GB, topped=5 * _GB, most_extra=None
    ) == Decimal(10)
    assert extra_gigabytes(
        25 * _GB, included=10 * _GB, topped=0, most_extra=4 * _GB
    ) == Decimal(4)


def test_no_setting_lets_a_credit_through_without_a_person() -> None:
    assert not [key for key in SETTING_KEYS if key.startswith("credit.")]
