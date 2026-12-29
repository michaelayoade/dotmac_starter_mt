"""An asset's value is raised, then found lower, and the asset is sold with the
money paid into the bank; another is written down to nothing and scrapped.
Made-up figures: each cost as the asset walks', raised by a quarter, then
assessed at half of the cost. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_assets.forms import DISPOSAL_BANK_ACCOUNT
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.books import ACCOUNTANT, open_account, open_books_hired
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.test_asset import COST

_ACCOUNTS = (
    ("asset_account_id", "asset"),
    ("written_off_account_id", "asset"),
    ("expense_account_id", "cost"),
    ("gain_loss_account_id", "cost"),
    ("value_loss_account_id", "cost"),
    ("reserve_account_id", "owed"),
    ("impairment_account_id", "asset"),
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E41")
def test_an_asset_is_revalued_impaired_and_then_sold_or_scrapped(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    open_books_hired(cast, held, f"{key}:books")
    with cast.acting(*ACCOUNTANT) as ctx:
        accounts = {
            field: open_account(ctx, held, field, group) for field, group in _ACCOUNTS
        }
        bank = open_account(ctx, held, "bank", "asset")
    with cast.acting("finance", "head_of_finance") as ctx:
        upsert_by_key(
            ctx.db,
            DISPOSAL_BANK_ACCOUNT.domain,
            DISPOSAL_BANK_ACCOUNT.key,
            bank,
            tenant_id=ctx.tenant_id,
        )
    with cast.acting("finance", "head_of_finance") as ctx:
        given = {
            "code": f"C{held.run[:6]}",
            "name": "Laptops",
            "months": "12",
            "residual_percent": "0",
            **accounts,
        }
        make(ctx, held, f"{key}:category", "category", "asset_category", given=given)

    def bought(name: str) -> None:
        """One asset on the books and in use from today."""
        with cast.acting("stores", "stores") as ctx:
            given = {"name": name, "acquired_on": today.isoformat()}
            make(ctx, held, f"{key}:{name}", name, "asset", given=given)
        cost = {
            "category": held.ids["category"],
            "cost": str(COST),
            "currency": "NGN",
        }
        for step, who, role, values in (
            ("record_cost", "accounts", "accountant", cost),
            ("put_in_use", "stores", "stores", {"on": today.isoformat()}),
        ):
            with cast.acting(who, role) as ctx:
                carry_out(
                    ctx,
                    kind("asset").model,
                    step,
                    UUID(held.ids[name]),
                    key=f"{key}:{name}:{step}",
                    values=values,
                )

    def assessed(name: str, asset: str, way: str, value: Decimal) -> None:
        with cast.acting("accounts", "accountant") as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "asset_valuation",
                given={
                    "asset_id": held.ids[asset],
                    "way": way,
                    "day": today.isoformat(),
                    "assessed": str(value),
                    "basis": "Made-up assessment",
                },
            )
            act(ctx, held, f"{key}:{name}:book", name, "asset_valuation", "book")

    def disposed(name: str, asset: str, method: str, proceeds: str, into: str) -> None:
        with cast.acting("finance", "head_of_finance") as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "asset_disposal",
                given={
                    "asset_id": held.ids[asset],
                    "method": method,
                    "requested_on": today.isoformat(),
                    "disposal_reason": "Made-up disposal",
                    "proceeds": proceeds,
                    "into": into,
                },
            )
        for who, action in (("finance head", "approve"), ("finance", "book")):
            with cast.acting(who, "head_of_finance") as ctx:
                act(
                    ctx,
                    held,
                    f"{key}:{name}:{action}",
                    name,
                    "asset_disposal",
                    action,
                )

    def books(*names: str) -> list[Decimal]:
        with cast.acting("accounts", "accountant") as ctx:
            return [balance(ctx, accounts[name]) for name in names]

    cost = Decimal(COST)
    raised = (cost * Decimal("1.25")).quantize(Decimal("0.01"))
    half = (cost / 2).quantize(Decimal("0.01"))

    bought("first")
    assessed("up", "first", "revaluation", raised)
    assert books("asset_account_id", "reserve_account_id") == [raised, cost - raised]
    # found lower: the reserve is used up first, the rest is a loss
    assessed("down", "first", "impairment", half)
    assert books("reserve_account_id", "value_loss_account_id") == [0, cost - half]
    disposed("sale", "first", "sale", str(half), "bank")
    with cast.acting("accounts", "accountant") as ctx:
        assert balance(ctx, bank) == half, "the money is not in the bank's account"
    assert books("asset_account_id", "impairment_account_id") == [0, 0]

    # written down to nothing, then scrapped: nothing left to lose
    bought("second")
    assessed("nothing", "second", "impairment", Decimal(0))
    lost = books("gain_loss_account_id")
    disposed("scrap", "second", "scrap", "0", "")
    assert books("asset_account_id", "impairment_account_id") == [0, 0]
    assert books("gain_loss_account_id") == lost, "a loss on what was worth nothing"
