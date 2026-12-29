"""A supplier made on its own page, and a payment carried to the bank, each
press by somebody hired with a role of the pack."""

from __future__ import annotations

from uuid import UUID

from tests.scenarios.books import HEAD
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast

CLERK = ("payables clerk", "payables_clerk")
SECOND_HEAD = ("second head of finance", "head_of_finance")


def new_supplier(
    cast: Cast, held: Held, key: str, name: str = "Made-up Supplies"
) -> str:
    """The clerk's "New supplier", with a new company's name. The company."""
    with cast.acting(*CLERK) as ctx:
        make(
            ctx,
            held,
            key,
            "supplier_terms",
            "supplier",
            given={"name": f"{name} {held.run[:8]}", "payment_days": "30"},
        )
        terms = ctx.db.get(kind("supplier").model, UUID(held.ids["supplier_terms"]))
        return str(terms.supplier)


def pay_by_two_heads(cast: Cast, held: Held, key: str) -> None:
    """``held``'s payment: one head of finance approves it, another pays it, and
    the same press sent again pays nothing more."""
    with cast.acting(*HEAD) as ctx:
        act(ctx, held, f"{key}:approve", "payment", "supplier_payment", "approve")
    for _ in range(2):
        with cast.acting(*SECOND_HEAD) as ctx:
            act(ctx, held, f"{key}:pay", "payment", "supplier_payment", "pay")
