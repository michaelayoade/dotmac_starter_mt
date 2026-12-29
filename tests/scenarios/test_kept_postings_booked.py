"""A bill booked while the application keeps no accounts is kept, and "Book what
was kept" on the month posts it. Stand-in: the ledger bound for that time is the
keeper an application without accounting binds. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_accounting.models import FiscalPeriod
from dotmac_kernel import booking
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party.directory import NewCompany, make_company
from sqlalchemy import select

from tests.scenarios import roles
from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CONTROLLER, SETUP, of


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E3")
def test_what_was_kept_is_booked(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        owed = open_account(ctx, held, "owed", "owed")
        cost = open_account(ctx, held, "expense", "cost")
    with cast.staff("buyer", SETUP | of(roles.TYPE_BILL)) as ctx:
        supplier = str(
            make_company(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                can=ctx.can,
                actor=UUID(ctx.actor_id),
                company=NewCompany(f"Made-up {held.run[:8]}", confirmed_new=True),
            )
        )
    reader = frozenset({"accounting.account.read"})
    with planted(booking, "_ledger", booking.OrderKeeper()):
        with cast.staff("typist", of(roles.TYPE_BILL)) as ctx:
            line = {
                "billed": "1",
                "unit_price": "100.00",
                "tax": "",
                "expense_account": cost,
            }
            make(
                ctx,
                held,
                f"{key}:bill",
                "bill",
                "supplier_bill",
                given={"supplier": supplier, "liability_account": owed},
                lines={"supplier_bill_line": [line]},
            )
        with cast.staff("booker", of(roles.BOOK_BILL)) as ctx:
            act(ctx, held, f"{key}:book", "bill", "supplier_bill", "book")
    with cast.staff("accounts", reader) as ctx:
        assert balance(ctx, owed) == 0, "posted while no accounts were kept"
    today = datetime.now(UTC).date()
    rights = CONTROLLER | {"accounting.settings.manage"}
    with cast.staff("controller", rights) as ctx:
        month = ctx.db.scalars(
            select(FiscalPeriod.id).where(
                FiscalPeriod.tenant_id == ctx.tenant_id,
                FiscalPeriod.start_date <= today,
                FiscalPeriod.end_date >= today,
            )
        ).one()
        carry_out(
            ctx,
            FiscalPeriod,
            "book_kept",
            UUID(str(month)),
            key=f"{key}:kept",
            values={"first_day": today.replace(day=1).isoformat()},
        )
    with cast.staff("accounts", reader) as ctx:
        assert balance(ctx, owed) == Decimal("-100.00")
        assert balance(ctx, cost) == Decimal("100.00")
