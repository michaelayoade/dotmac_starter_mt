"""A supplier made on its own page, and a payment carried to the bank, each
press by somebody hired with a role of the pack."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_payables import withholding
from dotmac_payables.bank_questions import HAND
from dotmac_payables.with_bank import bank_runs

from tests.scenarios.books import HEAD
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast

CLERK = ("payables clerk", "payables_clerk")
SECOND_HEAD = ("second head of finance", "head_of_finance")


def withholds_nothing(ctx: ListContext) -> None:
    """The company answers that it withholds no tax from suppliers: until it
    has answered, none is paid."""
    spec = withholding.ANSWER
    upsert_by_key(ctx.db, spec.domain, spec.key, "no", tenant_id=ctx.tenant_id)


def how_paid(how: str = HAND) -> dict[str, str]:
    """What approving a payment is told: only with Banking is there a choice."""
    return {"how_paid": how} if bank_runs() else {}


def approve_payment(
    ctx: ListContext, held: Held, key: str, name: str = "payment", how: str = HAND
) -> None:
    """The payment ``name`` approved, to be paid by hand or in a bank file."""
    values = how_paid(how)
    act(ctx, held, key, name, "supplier_payment", "approve", values=values)


def by_hand(
    ctx: ListContext, held: Held, name: str = "payment", **said: str
) -> dict[str, str]:
    """The answers of "Paid by hand" for the payment ``name``: what its form
    opens with, and what the person says instead."""
    pay = kind("supplier_payment").kind.declared.spec.action("pay")
    assert pay.initial is not None, "the form opens with nothing"
    return {**pay.initial(ctx, {"id": held.ids[name]}), **said}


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
        withholds_nothing(ctx)
        approve_payment(ctx, held, f"{key}:approve")
    for _ in range(2):
        with cast.acting(*SECOND_HEAD) as ctx:
            said = by_hand(ctx, held)
            act(
                ctx,
                held,
                f"{key}:pay",
                "payment",
                "supplier_payment",
                "pay",
                values=said,
            )
