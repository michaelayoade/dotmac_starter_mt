"""The day's rate is taken from the connected source, once. The source is a
stand-in; the real one is for phase 13.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from dotmac_fx_policy import rates
from dotmac_fx_policy.models import FXRateObservation
from dotmac_fx_policy.settings import FETCH_CURRENCIES
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import open_books
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E6")
def test_the_rate_of_the_day_is_kept_once(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        upsert_by_key(
            ctx.db,
            FETCH_CURRENCIES.domain,
            FETCH_CURRENCIES.key,
            "USD",
            tenant_id=ctx.tenant_id,
        )
    today = datetime.now(UTC).date()

    def source(db: object, tenant_id: object, code: str) -> object:
        return today, {"NGN": Decimal("1500")}

    with planted(rates, "partner", lambda _point: source):
        for wanted in ((1, 0), (0, 0)):  # the second round finds it there
            with cast.staff("setup", SETUP) as ctx:
                assert rates.fetch_day(ctx.db, ctx.tenant_id) == wanted
    with cast.staff("setup", SETUP) as ctx:
        kept = ctx.db.scalars(
            select(FXRateObservation).where(FXRateObservation.base_currency == "USD")
        ).one()
        assert Decimal(kept.rate) == Decimal("1500"), kept.rate
