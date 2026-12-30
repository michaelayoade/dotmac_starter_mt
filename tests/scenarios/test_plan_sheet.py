"""A plan's public sheet, the plan kept for one customer, and a stopped plan
brought back with a new price.

The sheet is the public page's own answer, asked without a sign-in. Written new,
not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_subscriptions.models import Offer, OfferVersion
from dotmac_subscriptions.open_to import closed_to
from dotmac_subscriptions.public_sheet import PUBLIC_SHEETS, plan_sheet
from sqlalchemy import select

from tests.scenarios.journey import Held, act, carry_out, later, make
from tests.scenarios.people import Cast, pressable
from tests.scenarios.selling import new_customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _sheet(cast: Cast, code: str) -> tuple[int, str]:
    """What a stranger gets at the plan's address."""
    with cast.staff("public page", frozenset()) as ctx:
        request = SimpleNamespace(
            state=SimpleNamespace(tenant=SimpleNamespace(id=ctx.tenant_id))
        )
        answer = plan_sheet(request, plan=code, db=ctx.db)  # type: ignore[arg-type]
    return answer.status_code, bytes(answer.body).decode()


def _price(cast: Cast, held: Held, key: str, amount: str) -> None:
    with cast.acting("products", "commercial_manager") as ctx:
        carry_out(
            ctx,
            Offer,
            "put_on_sale",
            UUID(held.ids["plan"]),
            key=key,
            values={
                "price_is": "catalog_price",
                "amount": amount,
                "price_who": "new",
                "currency": "NGN",
                "on_sale_from": ctx.now.date().isoformat(),
            },
        )


@pytest.mark.journey("J19")
def test_a_plan_is_shown_kept_and_brought_back(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    code = f"sheet-{held.run[:8]}"
    later(
        "fair use",
        "fair-use rules of a plan",
        decided="2026-12-26",
        paper="COORDINATION.md",
    )
    with cast.acting("products", "commercial_manager") as ctx:
        make(
            ctx,
            held,
            f"{key}:plan",
            "plan",
            "plan",
            given={
                "name": f"Made-up fibre {held.run[:6]}",
                "code": code,
                "price_is": "catalog_price",
                "amount": "100.00",
                "currency": "NGN",
                "on_sale_from": ctx.now.date().isoformat(),
                "down_kbps": "20000",
                "up_kbps": "10000",
                # the sheet is public: only a plan customers may choose has one
                "customers_may_choose": "true",
            },
        )
        plan = UUID(held.ids["plan"])

    # the sheet is published only while the company has switched it on
    assert _sheet(cast, code)[0] == 404
    cast.switch_on(PUBLIC_SHEETS)
    status, page = _sheet(cast, code)
    assert status == 200 and "NGN 100 every month" in page, page

    # kept for one customer: not on the public address, not open to another
    with cast.acting("desk", "agent") as ctx:
        named, other = (
            new_customer(ctx, company=f"Made-up {word} {held.run[:8]}").account.id
            for word in ("Kept For", "Somebody Else")
        )
    with cast.acting("products", "commercial_manager") as ctx:
        carry_out(
            ctx,
            Offer,
            "only_for_customer",
            plan,
            key=f"{key}:kept",
            values={"customer": str(named)},
        )
    assert _sheet(cast, code)[0] == 404, "a plan kept for one is public"
    with cast.acting("products", "commercial_manager") as ctx:
        row = ctx.db.get(Offer, plan)
        assert closed_to(ctx.db, ctx.tenant_id, row, named, by_customer=False) is None
        assert closed_to(ctx.db, ctx.tenant_id, row, other, by_customer=False)
        carry_out(
            ctx,
            Offer,
            "open_to_everybody",
            plan,
            key=f"{key}:open",
        )
    assert _sheet(cast, code)[0] == 200

    # stopped, then on sale again with a new price
    with cast.acting("products", "commercial_manager") as ctx:
        held.ids["version"] = str(
            ctx.db.scalars(
                select(OfferVersion.id).where(OfferVersion.offer_id == plan)
            ).one()
        )
        act(
            ctx,
            held,
            f"{key}:stop",
            "version",
            "plan_version",
            "stop_selling",
            values={"why": "Out of stock"},
        )
    assert _sheet(cast, code)[0] == 404, "a stopped plan is still published"
    with cast.acting("products", "commercial_manager") as ctx:
        assert "stop_selling" not in pressable(ctx, "plan_version", held.ids["version"])
    _price(cast, held, f"{key}:again", "120.00")
    status, page = _sheet(cast, code)
    assert status == 200 and "NGN 120 every month" in page, page
