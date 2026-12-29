"""Finance closes a month: a journal by hand goes through three people, the
month does not close while it waits, then closes, is reopened for a correction,
closed again and locked. Each closing and reopening is told to whoever the
administrator named: the walk reads the messages queued for them, not a
delivery. The month's own work (bank, write-off, revaluation, return, signed
reports) is played in test_month_end.

Each step is the command its page presses; no page is driven over HTTP.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_accounting import month_end, notices
from dotmac_accounting.models import FiscalPeriod
from dotmac_accounting.posting_settings import MONTH_TELL
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import assert_money_whole
from sqlalchemy import select

from tests.scenarios.books import closing_day, open_account, open_books
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.named_for_notices import named_for, queued_to
from tests.scenarios.people import Cast, balance, sees
from tests.scenarios.roles import (
    BOOKKEEPER,
    CONTROLLER,
    JOURNAL_APPROVER,
    JOURNAL_POSTER,
    SETUP,
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E4")
def test_a_month_is_closed(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    day = closing_day()
    reader = named_for(cast, held, key, notices.CLOSED, notices.REOPENED)

    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        upsert_by_key(
            ctx.db,
            MONTH_TELL.domain,
            MONTH_TELL.key,
            "true",
            tenant_id=ctx.tenant_id,
        )
    with cast.staff("setup", SETUP) as ctx:
        expense = open_account(ctx, held, "expense", "cost")
        owed = open_account(ctx, held, "accrued", "owed")
    with cast.staff("controller", CONTROLLER) as ctx:
        month = UUID(str(ctx.db.scalars(_month(ctx.tenant_id, day)).one().id))

    def journal(name: str, amount: str) -> UUID:
        with cast.staff("bookkeeper", BOOKKEEPER) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "journal",
                given={
                    "posting_date": day.isoformat(),
                    "description": "Accrual",
                    "currency_code": "NGN",
                },
                lines={
                    "journal_line": [
                        {"account_id": expense, "debit": amount, "credit": ""},
                        {"account_id": owed, "debit": "", "credit": amount},
                    ]
                },
            )
            _do(ctx, "journal", held.ids[name], "send_in", f"{key}:{name}:in")
        return UUID(held.ids[name])

    def approve_and_post(name: str) -> None:
        with cast.staff("approver", JOURNAL_APPROVER) as ctx:
            sees(ctx, "journal", held.ids[name])
            _do(ctx, "journal", held.ids[name], "approve", f"{key}:{name}:approve")
        with cast.staff("poster", JOURNAL_POSTER) as ctx:
            sees(ctx, "journal", held.ids[name])
            _do(ctx, "journal", held.ids[name], "post", f"{key}:{name}:post")

    # 1. sent in and not yet booked: the month does not close
    journal("accrual", "50.00")
    # the month's page lists what still stands
    with cast.staff("controller", CONTROLLER) as ctx:
        listed = month_end.section(ctx, str(month), limit=20, offset=0)
        assert listed, "the entry not yet booked is not listed on the month"
    with cast.staff("controller", CONTROLLER) as ctx:
        assert balance(ctx, expense) == 0, "booked before it was posted"
    # refused, whatever says so
    with (
        pytest.raises(ConflictError, match="Still open") as said,
        cast.staff("controller", CONTROLLER) as ctx,
    ):
        carry_out(ctx, FiscalPeriod, "close", month, key=f"{key}:early")
    assert said.value.code == "blocked"

    # 2. approved and posted by two other people; the close goes through
    approve_and_post("accrual")
    with cast.app_key(), cast.staff("controller", CONTROLLER) as ctx:
        assert balance(ctx, expense) == Decimal("50.00")
        assert balance(ctx, owed) == Decimal("-50.00")
        carry_out(ctx, FiscalPeriod, "close", month, key=f"{key}:close")
    with cast.staff("bookkeeper", BOOKKEEPER) as ctx:
        assert _status(ctx, day) == "SOFT_CLOSED"

    # 3. a correction: reopened with a reason, booked, closed again
    with cast.app_key(), cast.staff("controller", CONTROLLER) as ctx:
        carry_out(
            ctx,
            FiscalPeriod,
            "reopen",
            month,
            key=f"{key}:reopen",
            reason="One accrual was missed",
        )
    journal("correction", "5.00")
    approve_and_post("correction")
    with cast.app_key(), cast.staff("controller", CONTROLLER) as ctx:
        carry_out(ctx, FiscalPeriod, "close", month, key=f"{key}:again")
    with cast.staff("controller", CONTROLLER) as ctx:
        assert _status(ctx, day) == "SOFT_CLOSED"
        assert balance(ctx, expense) == Decimal("55.00")
        assert balance(ctx, owed) == Decimal("-55.00")
        assert_money_whole(ctx.db, ctx.tenant_id, expected={1, 2, 9})
    for code, times in ((notices.CLOSED, 2), (notices.REOPENED, 1)):
        sent = queued_to(cast, reader, code, f"{code}:{month}:")
        assert sent == times, f"{code}: {sent} messages of this month, not {times}"

    # 4. locked for good: it is not reopened again
    with cast.staff("controller", CONTROLLER) as ctx:
        carry_out(ctx, FiscalPeriod, "lock", month, key=f"{key}:lock")
    with cast.staff("controller", CONTROLLER) as ctx:
        assert _status(ctx, day) == "LOCKED"
    # refused, whatever says so
    with (
        pytest.raises(ConflictError) as said,
        cast.staff("controller", CONTROLLER) as ctx,
    ):
        carry_out(
            ctx,
            FiscalPeriod,
            "reopen",
            month,
            key=f"{key}:after-lock",
            reason="Too late",
        )
    assert said.value.code == "wrong_state"


def _month(tenant_id: UUID, day: date):  # type: ignore[no-untyped-def]
    return select(FiscalPeriod).where(
        FiscalPeriod.tenant_id == tenant_id,
        FiscalPeriod.start_date <= day,
        FiscalPeriod.end_date >= day,
    )


def _status(ctx, day: date) -> str:  # type: ignore[no-untyped-def]
    row = ctx.db.scalars(_month(ctx.tenant_id, day)).one()
    return str(getattr(row.status, "value", row.status))


def _do(ctx, code: str, record_id: str, action: str, key: str) -> None:  # type: ignore[no-untyped-def]
    from tests.scenarios.journey import kind

    carry_out(ctx, kind(code).model, action, UUID(record_id), key=key)
