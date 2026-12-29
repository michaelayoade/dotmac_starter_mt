"""The day an asset came into use: asked, with today filled in, and limited,
for "Put in use" and for a "Hand out" that brings it into use (D-1365).
Pressed by hired people with the standard pack's roles. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from dotmac_assets.models import Asset, AssetBook
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype_resource import _start_of
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _months_before(day: date, months: int) -> date:
    count = day.year * 12 + day.month - 1 - months
    return date(count // 12, count % 12 + 1, 1)


def _asset_with_cost(cast: Cast, held: Held, name: str, bought: date | None) -> UUID:
    key = f"walk:{held.run}"
    if "category" not in held.ids:
        with cast.staff("setup", SETUP) as ctx:
            open_books(ctx, held, f"{key}:books")
            accounts = {
                field: open_account(ctx, held, field, group)
                for field, group in (
                    ("asset_account_id", "asset"),
                    ("written_off_account_id", "asset"),
                    ("expense_account_id", "cost"),
                    ("gain_loss_account_id", "cost"),
                )
            }
        with cast.acting("finance", "head_of_finance") as ctx:
            given = {
                "code": f"C{held.run[:6]}",
                "name": "Laptops",
                "months": "12",
                "residual_percent": "0",
                **accounts,
            }
            make(
                ctx, held, f"{key}:category", "category", "asset_category", given=given
            )
    with cast.acting("stores", "stores") as ctx:
        given = {"name": name, "acquired_on": bought.isoformat() if bought else ""}
        make(ctx, held, f"{key}:{name}", name, "asset", given=given)
    with cast.acting("accounts", "accountant") as ctx:
        carry_out(
            ctx,
            kind("asset").model,
            "record_cost",
            UUID(held.ids[name]),
            key=f"{key}:{name}:cost",
            values={
                "category": held.ids["category"],
                "cost": "1200.00",
                "currency": "NGN",
            },
        )
    return UUID(held.ids[name])


@pytest.mark.parametrize("step", ["put_in_use", "hand_out"])
def test_only_a_day_that_can_be_is_taken(cast: Cast, step: str) -> None:
    held = Held()
    today = datetime.now(UTC).date()
    bought = _months_before(today, 2)
    old = _asset_with_cost(cast, held, "old", None)
    new = _asset_with_cost(cast, held, "new", bought)
    worker = cast.person("worker")

    def press(asset: UUID, on: date) -> None:
        values = {"on": on.isoformat()}
        if step == "hand_out":
            values["holder"] = str(worker)
        with cast.acting("stores", "stores") as ctx:
            carry_out(
                ctx,
                kind("asset").model,
                step,
                asset,
                key=f"walk:{held.run}:{uuid4()}",
                values=values,
            )

    for asset, on, words in (
        (new, today + timedelta(days=1), "still to come"),
        (new, bought - timedelta(days=1), "bought after that day"),
        (old, _months_before(today, 13), "more than 12 months back"),
    ):
        with pytest.raises(BadRequestError, match=words):
            press(asset, on)
    press(new, bought)
    press(old, _months_before(today, 12))
    with cast.acting("stores", "stores") as ctx:
        book = ctx.db.scalars(
            select(AssetBook).where(
                AssetBook.tenant_id == ctx.tenant_id, AssetBook.asset_id == new
            )
        ).one()
        assert book.start_on == bought
        assert book.written_through == _months_before(bought, 1)


def test_the_form_opens_with_the_companys_today(cast: Cast) -> None:
    held = Held()
    asset = _asset_with_cost(cast, held, "asset", None)
    step = next(s for s in Asset.__kind__.record_actions if s.code == "put_in_use")
    with cast.acting("stores", "stores") as ctx:
        opened = _start_of(Asset, step, ["on"])(ctx, asset)
        assert opened["on"] == company_day(ctx.db, ctx.tenant_id, ctx.now)
