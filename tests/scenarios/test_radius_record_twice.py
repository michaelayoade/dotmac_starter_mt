"""The sign-in server sends the same session record twice: the use is counted
once and no money moves.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_access.contracts import RecordAccounting
from dotmac_network_access.models import AccessSession, AccountingObservation
from dotmac_network_access.service import record_accounting
from sqlalchemy import func, select

from tests.scenarios.journey import Held, Missing, gap
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import FINANCE
from tests.scenarios.running import paying_customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J80")
def test_a_record_sent_twice_counts_once(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key)
    record = RecordAccounting(
        str(service),
        "nas-a",
        f"s-{held.run[:8]}",
        "interim",
        1000,
        2000,
        60,
        "walk",
        datetime.now(UTC),
        held.run,
    )
    money_before = {"cash": Decimal("100.00"), "revenue": -Decimal("100.00")}
    for _ in range(2):
        with cast.staff("collector", frozenset()) as ctx:
            record_accounting(ctx.db, tenant_id=ctx.tenant_id, command=record)
    with cast.staff("finance", FINANCE) as ctx:
        seen = ctx.db.scalar(select(func.count()).select_from(AccountingObservation))
        assert seen == 1, "kept twice"
        (session,) = ctx.db.scalars(select(AccessSession)).all()
        assert (session.input_octets, session.output_octets) == (1000, 2000)
        # by hand: 100.00 paid and charged for the plan; use adds nothing
        for role, amount in money_before.items():
            assert balance(ctx, held.ids[f"account:{role}"]) == amount
        assert balance(ctx, held.ids["account:customer_credit"]) == 0
    raise Missing(
        "a record sent twice, not fully played:\n"
        + "\n".join(
            (gap("usage rating", "use priced once where a plan charges by use"),)
        )
    )
