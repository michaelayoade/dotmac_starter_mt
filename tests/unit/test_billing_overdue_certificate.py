"""The part that waits for a certificate is not overdue (D-758). No database:
the statements are read, not run. Not run yet."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from dotmac_billing import overdue, report_datasets
from dotmac_kernel.cache import TenantScope

QUERY = SimpleNamespace(
    period_end=None, moment=datetime(2026, 6, 1, tzinfo=UTC), zone=UTC
)


def test_the_overdue_list_takes_the_kept_part_off() -> None:
    sql, _, _ = overdue._Reader()._asked(TenantScope(uuid4()), QUERY)
    assert "o.open_amount - least(o.kept, o.open_amount) > 0" in sql


def test_the_books_check_still_counts_it_as_unpaid() -> None:
    assert "o.open_amount AS unpaid" in report_datasets._CHECK


def test_the_list_by_age_shows_it_apart() -> None:
    names = [column.name for column in report_datasets.OPEN_ITEMS.columns]
    assert {"open", "certificate", "certificate_age"} <= set(names)
