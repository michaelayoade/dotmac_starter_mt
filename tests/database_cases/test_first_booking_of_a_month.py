"""D-2192: an entry posted by hand on the 1st, into a month nobody has opened
yet, opens it. Written, never run.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from dotmac_accounting.models import FiscalPeriod, PeriodEvent
from sqlalchemy import select

from tests.database_cases.shared import needs
from tests.scenarios import books, journals
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("accounting")


def test_the_first_entry_opens_the_month(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    key = f"case:{held.run}"
    # the year and its months by the pages, none of them opened
    monkeypatch.setattr(books, "carry_out", lambda *args, **kwargs: None)
    books.open_books_hired(cast, held, key)
    with cast.acting(*books.ACCOUNTANT) as ctx:
        cost = books.open_account(ctx, held, "bought", "cost")
        owed = books.open_account(ctx, held, "owed", "owed")
    today: date = datetime.now(UTC).date()
    journals.booked(
        cast, held, f"{key}:entry", "entry", today, ((cost, owed, "40.00"),)
    )
    with cast.staff("setup", frozenset()) as ctx:
        month = ctx.db.scalars(
            select(FiscalPeriod).where(
                FiscalPeriod.tenant_id == ctx.tenant_id,
                FiscalPeriod.start_date <= today,
                FiscalPeriod.end_date >= today,
            )
        ).one()
        opened = ctx.db.scalars(
            select(PeriodEvent.actor_ref).where(
                PeriodEvent.tenant_id == ctx.tenant_id,
                PeriodEvent.period_id == month.id,
            )
        ).all()
        assert opened == ["system:months"]
