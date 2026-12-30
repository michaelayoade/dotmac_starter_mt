"""The day of a restore's pause (D-1795). Written new, not run.

Stand-ins: no database; the company's zone is given by the case.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from dotmac_kernel import display
from dotmac_kernel.cache import TenantScope
from dotmac_numbering import restore


def test_half_past_midnight_on_the_first_is_the_new_month(monkeypatch) -> None:
    lagos = SimpleNamespace(timezone=ZoneInfo("Africa/Lagos"))
    monkeypatch.setattr(display, "load_display", lambda *a: lagos)
    at = datetime(2026, 3, 31, 23, 30, tzinfo=UTC)  # 00:30 on 1 April in Lagos
    assert restore._day_of(None, TenantScope(uuid.uuid4()), at) == date(2026, 4, 1)


def test_the_periods_a_person_answers_for() -> None:
    day = date(2026, 1, 15)
    assert restore.asked_periods(day, "monthly") == ("2025-12", "2026-01", "2026-02")
    assert restore.asked_periods(day, "yearly") == ("2025", "2026", "2027")
    assert restore._periods_from("2025-11", day) == -2
    assert restore._periods_from("2026-02", day) == 1
    assert restore._periods_from("2025", day) == -1


@pytest.mark.parametrize(
    ("answered", "asks", "gives"),
    [(None, True, 141), (190, False, 191), (0, False, 141)],
)
def test_an_earlier_year_asks_until_the_highest_number_is_said(
    monkeypatch, answered, asks, gives
) -> None:
    """D-1966: claims of 2025, last known 40; a restore in June 2027."""
    found = SimpleNamespace(
        mark="m",
        restored_from=None,
        restored_until=datetime(2027, 6, 15, tzinfo=UTC),
    )
    monkeypatch.setattr(restore, "last_restore", lambda db: found)
    monkeypatch.setattr(
        restore,
        "restore_numbers",
        lambda *a: SimpleNamespace(read=False, times=1, last={}),
    )
    monkeypatch.setattr(restore, "_day_of", lambda *a: date(2027, 6, 15))
    monkeypatch.setattr(restore, "_left_free", lambda *a: 100)
    moved = restore.past_restore(
        None,
        scope=TenantScope(uuid.uuid4()),
        series_code="claim",
        period_key="2025",
        next_value=41,
        restored_for=None,
        receipt_model=None,
        every_period="*",
        said_earlier=lambda mark: answered,
    )
    assert (moved.asks, moved.next_value) == (asks, gives)
