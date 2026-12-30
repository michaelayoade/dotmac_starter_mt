"""A payment bounces while tax is switched off (D-1465). The bounce is saved and
its booking waits: it names the tax by id, for which no account is set. With tax
back, "book again" words it and books it, once. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_accounting.models import RefusedBooking
from dotmac_billing import tax_back, vat_sent
from dotmac_billing.models import BillingAccount, ConfirmedSettlement
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import BOUNCE, FINANCE


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _waiting(cast: Cast) -> int:
    with cast.staff("finance", FINANCE) as ctx:
        rows = ctx.db.scalars(
            select(RefusedBooking).where(RefusedBooking.settled_at.is_(None))
        )
        return len(rows.all())


def _books(cast: Cast, held: Held) -> tuple[Decimal, Decimal]:
    with cast.staff("finance", FINANCE) as ctx:
        return (
            balance(ctx, held.ids["account:cash"]),
            balance(ctx, held.ids["account:receivable"]),
        )


@pytest.mark.journey("J40")
def test_a_bounce_while_tax_is_off_is_booked_when_it_is_back(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    with cast.staff("finance", FINANCE) as ctx:
        carry_out(
            ctx,
            BillingAccount,
            "record_payment",
            UUID(held.ids["account_of_customer"]),
            key=f"{key}:paid",
            values={
                "amount": TOTAL,
                "paid_on": datetime.now(UTC).date().isoformat(),
                "reference": f"PAY-{held.run[:10]}",
                "paid_into": "not known",
            },
        )
    with cast.staff("finance", FINANCE) as ctx:
        payment = ctx.db.scalars(select(ConfirmedSettlement.id)).one()
    paid = _books(cast, held)
    with monkeypatch.context() as off:
        # both of the tax module's answers to billing are away
        off.setattr(vat_sent, "facts", lambda: None)
        off.setattr(tax_back, "_registers", lambda: ())
        with cast.staff("finance", BOUNCE) as ctx:
            carry_out(
                ctx,
                ConfirmedSettlement,
                "bounced",
                payment,
                key=f"{key}:bounced",
                values={"back": "", "why": "The bank returned it"},
            )
        assert _waiting(cast) == 1, "the bounce is not listed as not booked"
        cast.run_job("accounting", "accounting.book_again")
        assert _waiting(cast) == 1, "booked with a tax nobody could word"
        assert _books(cast, held) == paid
    cast.run_job("accounting", "accounting.book_again")
    assert _waiting(cast) == 0, "still refused with tax back"
    after = _books(cast, held)
    assert after[0] == 0, "cash still holds money that is gone"
    assert after[1] == Decimal(TOTAL), "not owed again"
    cast.run_job("accounting", "accounting.book_again")
    assert _books(cast, held) == after, "booked twice"
