"""Stock of items in a group is booked on the group's accounts: the group above
answers where the item's own group names none, the item's own account wins, and
a change counts for new bookings only. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal

import pytest
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.lists import FieldErrors, ListContext
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import RECEIVE_STOCK, SETUP, STOCK_SETUP, of

_UNUSED = ("lot", "lot_code", "serial", "serial_numbers", "place", "reservation")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def choose(ctx: ListContext, held: Held, key: str, name: str, **accounts: str) -> None:
    """The group's "Choose ledger accounts", every question answered."""
    values = {
        "stock": "",
        "cost": "",
        "adjustment": "",
        **accounts,
    }
    act(ctx, held, key, name, "item_category", "accounts", values=values)


@pytest.mark.journey("E33")
def test_the_group_names_where_stock_is_booked(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    keeper = SETUP | of(STOCK_SETUP) | {"inventory.item_category.change"}
    with cast.staff("setup", keeper) as ctx:
        company = {
            name: open_account(ctx, held, name, group)
            for name, group in (
                ("stock_account", "asset"),
                ("cost_account", "cost"),
                ("intake_account", "owed"),
                ("adjustment_account", "cost"),
                ("difference_account", "cost"),
            )
        }
        above = open_account(ctx, held, "above_cost", "cost")
        nearer = open_account(ctx, held, "group_stock", "asset")
        own = open_account(ctx, held, "item_cost", "cost")
        make(
            ctx,
            held,
            f"{key}:posting",
            "posting",
            "stock_posting",
            given={"name": "Stock", "books": "true", **company},
        )
        make(
            ctx,
            held,
            f"{key}:above",
            "above",
            "item_category",
            given={"code": f"A{held.run}"},
        )
        choose(ctx, held, f"{key}:above:accounts", "above", cost=above)
        make(
            ctx,
            held,
            f"{key}:group",
            "group",
            "item_category",
            given={"code": f"G{held.run}", "parent": held.ids["above"]},
        )
        choose(ctx, held, f"{key}:group:accounts", "group", stock=nearer)
        for name, extra in (("plain", {}), ("special", {"cost_account": own})):
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "item",
                given={
                    "sku": f"{name}-{held.run}",
                    "category_id": held.ids["group"],
                    **extra,
                },
            )
        make(ctx, held, f"{key}:warehouse", "warehouse", "warehouse")

    def move(name: str, kind: str, item: str, quantity: str, cost: str) -> None:
        line = {
            "item": held.ids[item],
            "quantity": quantity,
            "unit_cost": cost,
            **dict.fromkeys(_UNUSED, ""),
        }
        incoming = kind == "receipt"
        with cast.staff("store", of(RECEIVE_STOCK)) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "stock_movement",
                given={
                    "movement": kind,
                    "happened_on": ctx.now.date().isoformat(),
                    "to_warehouse": held.ids["warehouse"] if incoming else "",
                    "from_warehouse": "" if incoming else held.ids["warehouse"],
                },
                lines={"stock_movement_line": [line]},
            )
            act(ctx, held, f"{key}:{name}:book", name, "stock_movement", "book")

    move("in_plain", "receipt", "plain", "2", "50.00")
    move("in_special", "receipt", "special", "2", "30.00")
    move("out_plain", "issue", "plain", "1", "")
    move("out_special", "issue", "special", "1", "")

    reader = frozenset({"accounting.account.read"})
    with cast.staff("accounts", reader) as ctx:
        # the group's stock account, not the company's
        assert balance(ctx, nearer) == Decimal("80.00")
        assert balance(ctx, company["stock_account"]) == Decimal("0")
        # one used from the group above, one from the item's own
        assert balance(ctx, above) == Decimal("50.00")
        assert balance(ctx, own) == Decimal("30.00")

    with cast.staff("setup", keeper) as ctx:
        later = open_account(ctx, held, "later_cost", "cost")
        choose(ctx, held, f"{key}:above:change", "above", cost=later)
    move("out_again", "issue", "plain", "1", "")
    with cast.staff("accounts", reader) as ctx:
        assert balance(ctx, above) == Decimal("50.00"), "posted entries stay"
        assert balance(ctx, later) == Decimal("50.00")

    # the stores' own rights change the rest of a record, never an account
    stores = keeper - {"accounting.settings.manage"}
    with cast.staff("stores", stores) as ctx:
        item = kind("item")
        seen = item.kind.declared.spec.version.read(ctx, held.ids["plain"])
        with pytest.raises(FieldErrors):
            save(
                ctx,
                item,
                held.ids["plain"],
                {"cost_account": later},
                {},
                seen,
                key=f"{key}:stores:account",
            )
        save(
            ctx,
            item,
            held.ids["plain"],
            {"description": "Changed by the stores"},
            {},
            seen,
            key=f"{key}:stores:other",
        )

    # before the press: what stays on the group's old stock account
    with cast.staff("setup", keeper) as ctx:
        action = next(
            a
            for a in kind("item_category").kind.declared.spec.actions
            if a.code == "accounts"
        )
        assert action.works_out is not None
        shown = action.works_out(
            ctx, held.ids["group"], {"stock": company["stock_account"]}
        )
        # one special piece is left: both plain ones were issued
        assert shown.totals[0][1] == Decimal("30.00")
        choose(
            ctx,
            held,
            f"{key}:group:move",
            "group",
            stock=company["stock_account"],
        )
    with cast.staff("accounts", reader) as ctx:
        assert balance(ctx, company["stock_account"]) == 0, "nothing moves by itself"

    # an item's own account: the form is refused, the action says what stays
    move("in_again", "receipt", "plain", "1", "50.00")
    with cast.staff("setup", keeper) as ctx:
        item = kind("item")
        seen = item.kind.declared.spec.version.read(ctx, held.ids["plain"])
        with pytest.raises(FieldErrors):
            save(
                ctx,
                item,
                held.ids["plain"],
                {"stock_account": nearer},
                {},
                seen,
                key=f"{key}:item:own",
            )
        action = next(a for a in item.kind.declared.spec.actions if a.code == "move")
        assert action.works_out is not None
        shown = action.works_out(
            ctx, held.ids["plain"], {"group": held.ids["group"], "stock": nearer}
        )
        assert shown.totals[0][1] == Decimal("50.00")
        act(
            ctx,
            held,
            f"{key}:item:move",
            "plain",
            "item",
            "move",
            values={"group": held.ids["group"], "stock": nearer},
        )
