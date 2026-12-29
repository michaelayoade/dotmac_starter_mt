"""The catalogue: a family of plans, a plan, and it stops being sold.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_subscriptions.models import Offer, OfferVersion
from sqlalchemy import select

from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast, pressable, seen
from tests.scenarios.roles import PRICE_PLAN, of


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J19")
def test_a_plan_is_put_on_sale_and_stopped(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("product", of(PRICE_PLAN)) as ctx:
        make(
            ctx,
            held,
            f"{key}:plan",
            "plan",
            "plan",
            given={
                "name": f"Made-up fibre {held.run[:6]}",
                "code": f"fibre-{held.run[:6]}",
                "price_is": "catalog_price",
                "amount": "100.00",
                "currency": "NGN",
                "on_sale_from": ctx.now.date().isoformat(),
                "down_kbps": "20000",
                "up_kbps": "10000",
            },
        )
    with cast.staff("product", of(PRICE_PLAN)) as ctx:
        (version,) = ctx.db.scalars(
            select(OfferVersion).where(OfferVersion.offer_id == UUID(held.ids["plan"]))
        ).all()
        held.ids["version"] = str(version.id)
        assert "stop_selling" in pressable(ctx, "plan_version", held.ids["version"])
        act(
            ctx,
            held,
            f"{key}:stop",
            "version",
            "plan_version",
            "stop_selling",
            values={"why": "Replaced"},
        )
    with cast.staff("product", of(PRICE_PLAN)) as ctx:
        left = pressable(ctx, "plan_version", held.ids["version"])
        assert "stop_selling" not in left, "stopped twice"


@pytest.mark.journey("J19")
def test_a_plan_has_its_family_and_its_region(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    boss = ("first administrator", "staff")

    def new(record: str, what: str, **given: str) -> None:
        with cast.acting(*boss) as ctx:
            make(ctx, held, f"{key}:{record}", record, what, given=given)

    new("region", "region", name=f"Made-up north {held.run[:6]}")
    new(
        "family",
        "plan_family",
        code=f"home-{held.run[:8]}",
        name=f"Made-up home {held.run[:8]}",
        service_kind="internet",
    )
    with cast.acting(*boss) as ctx:
        day = ctx.now.date().isoformat()
    new(
        "plan",
        "plan",
        name=f"Made-up fibre {held.run[:6]}",
        code=f"fibre-{held.run[:6]}",
        family_id=held.ids["family"],
        price_is="catalog_price",
        amount="100.00",
        currency="NGN",
        on_sale_from=day,
        down_kbps="20000",
        up_kbps="10000",
    )
    new(
        "sold",
        "plan_region",
        offer_id=held.ids["plan"],
        region_id=held.ids["region"],
    )
    # as the plan's page reads them
    with cast.acting(*boss) as ctx:
        plan = seen(ctx, "plan", held.ids["plan"])
        sold = seen(ctx, "plan_region", held.ids["sold"])
        assert plan is not None and sold is not None, "not on the pages"
        row = ctx.db.get(Offer, UUID(held.ids["plan"]))
        assert str(row.family_id) == held.ids["family"], "not in the family"
        assert str(sold["offer_id"]) == held.ids["plan"]
        assert str(sold["region_id"]) == held.ids["region"]
