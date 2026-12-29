"""The other application reads what a regulator's return needs from here: the
revenue of a closed month, from the posted ledger, and the number of staff at
its end. HR counts, a second person confirms before anything leaves, and both
lists are read with a key made for the connection. A figure that stops being
shared is taken back. Written new, not run.

Stand-ins: the other application is a reader in this process; the secret keys
are hashed with is made up; the figures' job is started by the walk. The books
are opened for the month the return is of.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_accounting.models import FiscalPeriod, JournalEntry
from dotmac_compliance_reporting import figure_share, headcount
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import open_books
from tests.scenarios.company import reporting_line
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.other_app import connection_key, hashing_keys, reading
from tests.scenarios.people import Cast

_BOSS = ("first administrator", "staff")
_ACCOUNTS = ("accounts", "accountant")
_HEAD = ("controller", "head_of_finance")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    with hashing_keys():
        yield made
    made.close()


@pytest.mark.journey("E74")
def test_the_figures_for_a_return_are_read(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    last = datetime.now(UTC).date().replace(day=1) - timedelta(days=1)
    first = last.replace(day=1)
    with cast.acting(*_BOSS) as ctx:
        then = datetime.combine(last, time(12), tzinfo=UTC)
        open_books(replace(ctx, now=then), held, f"{key}:books")
    _revenue_booked(cast, held, key, last.replace(day=15))
    with cast.acting(*_HEAD) as ctx:
        month = ctx.db.scalars(
            select(FiscalPeriod.id).where(
                FiscalPeriod.tenant_id == ctx.tenant_id,
                FiscalPeriod.start_date == first,
            )
        ).one()
        carry_out(ctx, FiscalPeriod, "close", UUID(str(month)), key=f"{key}:close")

    # a company that says months, as soon as they end
    with cast.acting(*_BOSS) as ctx:
        for setting, value in (
            (figure_share.PERIODS, "month"),
            (figure_share.DAYS_AFTER, 0),
        ):
            upsert_by_key(
                ctx.db, setting.domain, setting.key, value, tenant_id=ctx.tenant_id
            )
        make(
            ctx,
            held,
            f"{key}:shared",
            "shared",
            "figure_shared",
            given={"figure": "accounting.revenue", "shared": "true"},
        )

    _staff_counted(cast, held, key, first, last)
    cast.run_job("compliance_reporting", "compliance_reporting.figure_share")
    read_key = connection_key(
        cast, held, f"{key}:key", figure_share.READ_SCOPE, headcount.READ_SCOPE
    )

    with reading(cast, figure_share.RESOURCE, read_key) as other:
        (figure,) = other.changes()
        assert figure["code"] == "accounting.revenue"
        assert (figure["first"], figure["last"]) == (
            first.isoformat(),
            last.isoformat(),
        )
        assert figure["left_out"] is None, figure["left_out"]
        assert Decimal(figure["value"]) == Decimal("500.00")

        with cast.acting(*_BOSS) as ctx:
            item = kind("figure_shared")
            row = held.ids["shared"]
            save(
                ctx,
                item,
                row,
                {"shared": "false"},
                {},
                item.kind.declared.spec.version.read(ctx, row),
                key=f"{key}:stop-sharing",
            )
        cast.run_job("compliance_reporting", "compliance_reporting.figure_share")
        (gone,) = other.changes()
        assert gone["value"] is None and gone["left_out"] == "no longer shared"

    with reading(cast, headcount.RESOURCE, read_key) as other:
        rows = other.changes()
        assert rows and sum(int(row["value"]) for row in rows) == 2, rows
        assert {int(row["total"]) for row in rows} == {2}
        assert not [f for row in rows for f in row if "name" in f or "person" in f]


def _revenue_booked(cast: Cast, held: Held, key: str, day: date) -> None:
    with cast.acting(*_ACCOUNTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:journal",
            "journal",
            "journal",
            given={
                "posting_date": day.isoformat(),
                "description": "The month's sales",
                "currency_code": "NGN",
            },
            lines={
                "journal_line": [
                    {
                        "account_id": held.ids["account:receivable"],
                        "debit": "500.00",
                        "credit": "",
                    },
                    {
                        "account_id": held.ids["account:revenue"],
                        "debit": "",
                        "credit": "500.00",
                    },
                ]
            },
        )
        act(ctx, held, f"{key}:send-in", "journal", "journal", "send_in")
    with cast.acting(*_HEAD) as ctx:
        entry = UUID(held.ids["journal"])
        carry_out(ctx, JournalEntry, "approve", entry, key=f"{key}:approve")
    with cast.acting(*_ACCOUNTS) as ctx:
        carry_out(ctx, JournalEntry, "post", entry, key=f"{key}:post")


def _staff_counted(cast: Cast, held: Held, key: str, first: date, last: date) -> None:
    """Two people on the staff at the month's end; HR counts them, the
    accountant judges the small groups and confirms."""
    reporting_line(
        cast, held, key, ("engineer", "staff"), ("lead", "staff"), joined=first
    )
    with cast.acting("hr", "hr_manager") as ctx:
        make(
            ctx,
            held,
            f"{key}:count",
            "count",
            "headcount_statement",
            given={"first": first.isoformat(), "last": last.isoformat()},
        )
    with cast.acting(*_ACCOUNTS) as ctx:
        act(ctx, held, f"{key}:confirm", "count", "headcount_statement", "share")
