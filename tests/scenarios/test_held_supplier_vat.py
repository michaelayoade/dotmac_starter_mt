"""VAT on a supplier's bill that may be claimed only when the bill is paid: the
account is set up to hold it, the bill is paid in two halves, and the ledger and
the tax register say the same after every press.

D-1710: a payables refusal reaches a page's button as a fault with a reference
number, so the two sentences of payables asked here stop the walk until it is
repaired. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal

import pytest
from dotmac_kernel.lists import FieldErrors
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.kind_conformance import World
from dotmac_payables.models import PaymentObligation
from dotmac_tax.models import TaxReturn
from dotmac_tax.settings import RETURN_NEEDS_APPROVAL, RETURN_SECOND_PERSON
from sqlalchemy import select

from tests.scenarios import roles
from tests.scenarios.held_vat import (
    UNDOER,
    agrees,
    back,
    claims,
    hold_tax,
    june_bill,
    lower_the_rate,
    on,
    pay,
    press_door,
    set_up,
    typed_bill,
    vat_period,
)
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP, TAX_OFFICER, TREASURY, of

CREDITS = frozenset(
    {
        "accounting.account.read",
        "payables.supplier_bill.read",
        "payables.supplier_credit.read",
        "payables.supplier_credit.change",
        "payables.supplier_credit.book",
        "payables.supplier_credit_line.change",
        "party.party.read",
        "payables.supplier.read",
    }
)
CREDIT_UNDOER = frozenset(
    {"payables.supplier_credit.read", "payables.supplier_credit.reverse"}
)
AHEAD = frozenset(
    {
        "accounting.account.read",
        "payables.supplier_bill.read",
        "payables.supplier_advance.read",
        "payables.supplier_advance.change",
        "payables.supplier_advance.pay",
        "payables.supplier_advance_use.read",
        "payables.supplier_advance_use.change",
        "payables.supplier_advance_use.apply",
        "payables.supplier_advance_use.reverse",
        "party.party.read",
        "payables.supplier.read",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


REFUNDS = frozenset(
    {
        "accounting.account.read",
        "payables.supplier_credit.read",
        "payables.supplier_refund.read",
        "payables.supplier_refund.reverse",
        "payables.supplier_payment.pay",
        "party.party.read",
        "banking.account.read",
        "payables.supplier.read",
    }
)


def _file_july(cast: Cast, held: Held, key: str) -> None:
    from dotmac_tax import returns

    with cast.staff("setup", SETUP) as ctx:
        for spec in (RETURN_SECOND_PERSON, RETURN_NEEDS_APPROVAL):
            upsert_by_key(
                ctx.db, spec.domain, spec.key, "false", tenant_id=ctx.tenant_id
            )
    period = vat_period(cast, held, 7, 31)
    with cast.staff("tax officer", TAX_OFFICER) as ctx:
        returns.make_return(ctx, period, {})
    for step in ("prepare", "file"):
        with cast.staff("tax officer", TAX_OFFICER) as ctx:
            made = ctx.db.scalars(
                select(TaxReturn).where(TaxReturn.obligation_id == period)
            ).one()
            carry_out(ctx, TaxReturn, step, made.id, key=f"{key}:{step}")


def _credit(cast: Cast, held: Held, key: str, name: str, day: date) -> None:
    """Half the bill credited, typed and booked."""
    with cast.staff("credit clerk", CREDITS) as ctx:
        line = {
            "description": "Half not delivered",
            "credited": "1",
            "unit_price": "50.00",
            "tax": "3.75",
            "tax_account": held.ids["own:vat_held"],
            "expense_account": held.ids["own:bought"],
            "bill_line": "",
        }
        make(
            ctx,
            held,
            f"{key}:{name}",
            name,
            "supplier_credit",
            given={
                "supplier": held.ids["supplier"],
                "supplier_number": f"{name}-{held.run[:6]}",
                "credited_on": day.isoformat(),
                "bill": held.ids["bill"],
                "currency_code": "NGN",
                "liability_account": held.ids["own:owed"],
                "explanation": "Half not delivered",
            },
            lines={"supplier_credit_line": [line]},
        )
    with cast.staff("credit clerk", CREDITS) as ctx:
        act(ctx, held, f"{key}:{name}:book", name, "supplier_credit", "book")


@pytest.mark.journey("E32")
def test_held_vat_is_claimed_as_the_bill_is_paid(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    set_up(cast, held, key)
    hold_tax(cast, held, key)
    june_bill(cast, held, key)
    agrees(cast, held, "7.50", "0")

    # July is filed before its payment is recorded, and the rate is lowered
    _file_july(cast, held, f"{key}:july")
    lower_the_rate(cast, held, on(7, 1))

    pay(cast, held, key, "first", "53.75", on(7, 10))
    agrees(cast, held, "3.75", "3.75")
    # the first day no filed return covers, at the rate of the bill's day
    assert claims(cast, held) == [(on(8, 1), Decimal("3.75"))]

    pay(cast, held, key, "second", "53.75", on(9, 10))
    agrees(cast, held, "0", "7.50")
    assert claims(cast, held) == [
        (on(8, 1), Decimal("3.75")),
        (on(9, 10), Decimal("3.75")),
    ]

    # the supplier credits half the bill after it was paid
    _credit(cast, held, key, "credit", on(10, 5))
    agrees(cast, held, "0", "3.75")


def test_a_payment_taken_back_takes_back_its_claim(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    set_up(cast, held, key)
    hold_tax(cast, held, key)
    june_bill(cast, held, key)
    pay(cast, held, key, "first", "53.75", on(7, 10))
    agrees(cast, held, "3.75", "3.75")
    with cast.staff("undoer", frozenset(UNDOER)) as ctx:
        act(
            ctx,
            held,
            f"{key}:reverse",
            "first",
            "supplier_payment",
            "reverse",
            values=back("Not sent"),
        )
    agrees(cast, held, "7.50", "0")


def test_a_credit_that_split_held_vat_is_paid_back_and_the_refund_reversed(
    cast: Cast,
) -> None:
    """D-1316: money moves, the tax does not."""
    held = Held()
    key = f"walk:{held.run}"
    set_up(cast, held, key)
    hold_tax(cast, held, key)
    june_bill(cast, held, key)
    pay(cast, held, key, "first", "107.50", on(7, 10))
    _credit(cast, held, key, "credit", on(10, 5))
    agrees(cast, held, "0", "3.75")
    with cast.staff("treasury", TREASURY) as ctx:
        given = {"currency_code": "NGN", "cash_account_ref": held.ids["own:bank"]}
        make(ctx, held, f"{key}:account", "account", "bank_account", given=given)
    with cast.staff("payer", REFUNDS) as ctx:
        make(
            ctx,
            held,
            f"{key}:refund",
            "refund",
            "supplier_refund",
            given={
                "supplier": held.ids["supplier"],
                "credit": held.ids["credit"],
                "advance": "",
                "refunded_on": on(10, 8).isoformat(),
                "currency_code": "NGN",
                "refunded": "26.88",
                "received_into": held.ids["account"],
            },
        )
    with cast.staff("payer", REFUNDS) as ctx:
        act(ctx, held, f"{key}:refund:record", "refund", "supplier_refund", "record")
    agrees(cast, held, "0", "3.75")
    with cast.staff("payer", REFUNDS) as ctx:
        act(
            ctx,
            held,
            f"{key}:refund:reverse",
            "refund",
            "supplier_refund",
            "reverse",
            values=back("Not received"),
        )
    agrees(cast, held, "0", "3.75")


def paid_ahead(cast: Cast, held: Held, key: str) -> None:
    """53.75 paid ahead, and its use against the bill saved, not yet applied."""
    with cast.staff("buyer", AHEAD) as ctx:
        make(
            ctx,
            held,
            f"{key}:advance",
            "advance",
            "supplier_advance",
            given={
                "supplier": held.ids["supplier"],
                "paid_on": on(7, 3).isoformat(),
                "currency_code": "NGN",
                "paid": "53.75",
                "paid_from_account": held.ids["own:bank"],
                "advance_account": held.ids["own:ahead"],
            },
        )
    with cast.staff("buyer", AHEAD) as ctx:
        act(ctx, held, f"{key}:advance:pay", "advance", "supplier_advance", "pay")
    # paid ahead is not yet a bill paid
    agrees(cast, held, "7.50", "0")
    with cast.staff("buyer", AHEAD) as ctx:
        owing = ctx.db.scalars(
            select(PaymentObligation.id).where(
                PaymentObligation.tenant_id == ctx.tenant_id
            )
        ).one()
        make(
            ctx,
            held,
            f"{key}:use",
            "use",
            "supplier_advance_use",
            given={
                "advance": held.ids["advance"],
                "obligation": str(owing),
                "used_on": on(7, 10).isoformat(),
                "currency_code": "NGN",
                "taken": "53.75",
            },
        )


def test_an_advance_taken_off_the_bill_claims_and_putting_it_back_takes_back(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    set_up(cast, held, key)
    hold_tax(cast, held, key)
    june_bill(cast, held, key)
    paid_ahead(cast, held, key)
    with cast.staff("buyer", AHEAD) as ctx:
        act(ctx, held, f"{key}:use:apply", "use", "supplier_advance_use", "apply")
    agrees(cast, held, "3.75", "3.75")
    with cast.staff("buyer", AHEAD) as ctx:
        act(
            ctx,
            held,
            f"{key}:use:reverse",
            "use",
            "supplier_advance_use",
            "reverse",
            values=back("Wrong bill"),
        )
    agrees(cast, held, "7.50", "0")


def test_the_door_takes_a_new_asset_account_only(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    set_up(cast, held, key)
    new, claim = held.ids["own:vat_held"], held.ids["own:vat_in"]

    def refused(held_on: str, words: str, goes_to: str = claim) -> None:
        with refused_saying(words):
            press_door(
                cast,
                held,
                f"{key}:{held_on}:{goes_to}:{words}",
                held_on=held_on,
                goes_to=goes_to,
            )

    # the accountant's box not ticked: said at the box
    with pytest.raises(FieldErrors) as unticked:
        press_door(
            cast, held, f"{key}:unticked", held_on=new, goes_to=claim, ticked=False
        )
    assert set(unticked.value.errors) == {"accountant"}
    refused(held.ids["own:bought"], "Choose a new account for this: an asset account.")
    # nor may it go to a cost account, for good
    refused(new, "is an asset or a liability account.", goes_to=held.ids["own:bought"])
    refused(held.ids["own:bank"], "Choose a new account for this")
    # a bill handed in, not booked: nothing is in the books yet
    typed_bill(cast, held, key, tax_account=held.ids["own:ahead"])
    refused(held.ids["own:ahead"], "a bill handed in already names this one.")
    # once booked it has an entry
    with cast.staff("booker", of(roles.BOOK_BILL)) as ctx:
        act(ctx, held, f"{key}:book", "bill", "supplier_bill", "book")
    refused(held.ids["own:ahead"], "this one already has entries in the books.")

    hold_tax(cast, held, key)
    # said once: where it goes can't be said again, otherwise
    with refused_saying("tax deferral is already declared for this account"):
        press_door(
            cast,
            held,
            f"{key}:again",
            held_on=new,
            goes_to=held.ids["own:ahead"],
        )


def test_a_held_line_without_a_tax_code_is_refused_at_booking(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    set_up(cast, held, key)
    hold_tax(cast, held, key)
    typed_bill(cast, held, key, tax_account=held.ids["own:vat_held"], tax_code="")
    with (
        refused_saying("Say the tax code of line 1"),
        cast.staff("booker", of(roles.BOOK_BILL)) as ctx,
    ):
        act(ctx, held, f"{key}:book", "bill", "supplier_bill", "book")
    agrees(cast, held, "0", "0")


def test_a_credit_over_claimed_vat_is_taken_back_and_made_again(cast: Cast) -> None:
    """D-1291: the wrong credit goes, then the payment can come back."""
    held = Held()
    key = f"walk:{held.run}"
    set_up(cast, held, key)
    hold_tax(cast, held, key)
    june_bill(cast, held, key)
    pay(cast, held, key, "first", "107.50", on(7, 10))
    _credit(cast, held, key, "credit", on(10, 5))
    agrees(cast, held, "0", "3.75")
    with cast.staff("undoer", frozenset(UNDOER)) as ctx:
        with refused_saying("credit has already settled this invoice's VAT"):
            act(
                ctx,
                held,
                f"{key}:early",
                "first",
                "supplier_payment",
                "reverse",
                values=back("Not sent"),
            )
    with cast.staff("credit undoer", CREDIT_UNDOER) as ctx:
        act(
            ctx,
            held,
            f"{key}:credit:reverse",
            "credit",
            "supplier_credit",
            "reverse",
            values=back("Wrong bill"),
        )
    agrees(cast, held, "0", "7.50")
    with cast.staff("undoer", frozenset(UNDOER)) as ctx:
        act(
            ctx,
            held,
            f"{key}:reverse",
            "first",
            "supplier_payment",
            "reverse",
            values=back("Not sent"),
        )
    agrees(cast, held, "7.50", "0")
    pay(cast, held, key, "second", "107.50", on(9, 10))
    _credit(cast, held, key, "again", on(10, 6))
    agrees(cast, held, "0", "3.75")
