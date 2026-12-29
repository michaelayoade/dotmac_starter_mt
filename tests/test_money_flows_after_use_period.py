"""What an account that pays after use is invoiced for, when the charge is for
something used or bought once."""

from datetime import UTC, datetime
from types import SimpleNamespace

from dotmac_money_flows.documents import after_use_period

_DUE = datetime(2026, 12, 1, 23, 30, tzinfo=UTC)
_NOVEMBER = (datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC))


def _charge(kind, used_in=None):
    return SimpleNamespace(kind=kind, used_in=used_in, due_at=_DUE)


def test_extra_use_is_invoiced_for_the_month_it_was_used() -> None:
    assert after_use_period(_charge("usage", _NOVEMBER), "UTC") == _NOVEMBER


def test_an_order_line_is_invoiced_for_the_companys_day_it_was_due() -> None:
    starts, ends = after_use_period(_charge("one_off"), "Europe/Paris")
    assert (starts.day, ends.day) == (2, 3)


def test_a_recurring_charge_without_a_period_gets_none() -> None:
    assert after_use_period(_charge("service"), "UTC") is None
