"""Supplier money that is undone or comes back, on the real tax register and with
a bank account of ours: a payment cancelled, an advance and its refund, a refund
of a credit refused, VAT claimed when the bill is booked. Written, never run.

Figures: a bill of 50,000 and 3,750 of VAT; 5% withheld. An advance of 53,750,
of which 50,000 without VAT, keeps 2,500 back and sends 51,250. Half of it paid
back, 26,875, is 25,625 at the bank and 1,250 of tax.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_kernel.lists import ListContext
from dotmac_kernel.suggestions import Suggested
from dotmac_payables import withholding
from dotmac_payables.bank_questions import SHEET_LEFT, SHEET_WHICH
from dotmac_payables.models import SupplierInvoiceLine, SupplierPayment
from dotmac_payables.records import SupplierAdvance, SupplierPaymentSheet
from sqlalchemy import select

from tests.database_cases.shared import Press, at_once, met_it_done, needs, refused
from tests.database_cases.supplier_money import (
    CANCELLER,
    approved,
    books,
    in_register,
    our_bank,
    paid,
    payment_of,
    prepared,
    today,
    told,
    typed_bill,
)
from tests.database_cases.visit_bills import (
    BOOKER,
    Contractor,
    _setting,
    contractor,
    owed_on,
)
from tests.scenarios.books import open_account
from tests.scenarios.held_vat import back
from tests.scenarios.journey import act, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import PAY_SUPPLIER, SETUP, of
from tests.scenarios.test_held_supplier_vat import AHEAD, CREDITS, REFUNDS

ZERO = Decimal(0)
BILL_UNDOER = frozenset(
    {"payables.supplier_bill.read", "payables.supplier_bill.reverse"}
)
ADVANCE_UNDOER = frozenset(
    {"payables.supplier_advance.read", "payables.supplier_advance.reverse"}
)
REFUNDER = REFUNDS | {"payables.supplier_advance.read"}
Work = Callable[[ListContext], None]


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("payables", "tax", "accounting", "banking", "durable_timers")


def _press(
    made: Contractor, name: str, kind: str, action: str, key: str = "", **values: str
) -> Work:
    def work(ctx: ListContext) -> None:
        act(
            ctx,
            made.held,
            f"{made.key}:{name}:{action}{key}",
            name,
            kind,
            action,
            values=values,
        )

    return work


def _twice(made: Contractor, who: str, rights: frozenset[str], work: Work) -> None:
    """The same press sent twice: the second changes nothing."""
    for _ in range(2):
        with made.cast.staff(who, rights) as ctx:
            work(ctx)


def _bank(made: Contractor) -> Decimal:
    return made.stands("ledger:one")


# ------------------------------------------------------------------- cancelled


def test_an_approved_payment_is_cancelled(cast: Cast) -> None:
    """Nothing left, so nothing is booked and no return hears of the tax; the
    bill is free again."""
    made = contractor(cast, withheld=True)
    bill = typed_bill(made)
    prepared(made, bill, "53750.00", "wrong")
    approved(made, "wrong")
    undo = back("Typed twice")
    refused(
        cast,
        "bill undoer",
        BILL_UNDOER,
        _press(made, "bill", "supplier_bill", "reverse", ":early", **undo),
        "cancel that payment first",
    )
    cancel = _press(made, "wrong", "supplier_payment", "cancel", why="Made-up: wrong")
    _twice(made, "canceller", CANCELLER, cancel)

    payment = payment_of(made, "wrong")
    with cast.staff("payer", of(PAY_SUPPLIER)) as ctx:
        row = ctx.db.get(SupplierPayment, payment)
        assert row is not None
        number, status = row.number, str(row.status)
    assert status == "CANCELLED"
    assert in_register(made, f"supplier_payment:{number}") == (ZERO, ZERO)
    assert books(made) == (Decimal("-53750.00"), ZERO, ZERO)
    assert owed_on(made, bill) == Decimal("53750.00")

    prepared(made, bill, "53750.00", "right")
    approved(made, "right")
    paid(made, "right")
    assert books(made) == (ZERO, Decimal("-51250.00"), Decimal("-2500.00"))


def test_a_payment_that_was_paid_is_not_cancelled(cast: Cast) -> None:
    made = contractor(cast)
    bill = typed_bill(made)
    prepared(made, bill, "53750.00", "whole")
    approved(made, "whole")
    paid(made, "whole")
    cancel = _press(made, "whole", "supplier_payment", "cancel", why="Made-up: late")
    refused(cast, "canceller", CANCELLER, cancel, "not_applicable")
    assert books(made) == (ZERO, Decimal("-53750.00"), ZERO)


# --------------------------------------------------- an advance and its refund


def _advance(made: Contractor, name: str = "advance", **given: str) -> None:
    """53,750 paid ahead from the bank account ``one``; a draft."""
    with made.cast.staff("setup", SETUP) as ctx:
        ahead = open_account(ctx, made.held, "ahead", "asset")
    with made.cast.staff("buyer", AHEAD) as ctx:
        make(
            ctx,
            made.held,
            f"{made.key}:{name}",
            name,
            "supplier_advance",
            given={
                "supplier": str(made.person),
                "currency_code": "NGN",
                "paid_on": today(),
                "paid": "53750.00",
                "before_tax": "50000.00",
                "paid_from_account": made.account("ledger:one"),
                "advance_account": ahead,
                "reference": f"REF-{name}",
                **given,
            },
        )


def _refund(made: Contractor, name: str, amount: str, **given: str) -> None:
    """Money the supplier paid back into the bank account ``one``; a draft."""
    with made.cast.staff("refunder", REFUNDER) as ctx:
        make(
            ctx,
            made.held,
            f"{made.key}:{name}",
            name,
            "supplier_refund",
            given={
                "supplier": str(made.person),
                "currency_code": "NGN",
                "refunded_on": today(),
                "refunded": amount,
                "received_into": made.held.ids["one"],
                "credit": "",
                "advance": "",
                "reference": f"REF-{name}",
                **given,
            },
        )


def test_an_advance_is_partly_paid_back_and_all_of_it_undone(cast: Cast) -> None:
    made = contractor(cast, withheld=True)
    our_bank(made, "one")
    _advance(made)
    pay = _press(made, "advance", "supplier_advance", "pay")
    _twice(made, "buyer", AHEAD, pay)
    with cast.staff("buyer", AHEAD) as ctx:
        advance = ctx.db.get(SupplierAdvance, UUID(made.held.ids["advance"]))
        assert advance is not None
        source = f"supplier_advance:{advance.number}"

    def stands(bank: str, ahead: str, tax: str, base: str) -> None:
        assert (_bank(made), made.stands("ahead"), made.stands("wht")) == (
            Decimal(bank),
            Decimal(ahead),
            Decimal(tax),
        )
        assert in_register(made, source) == (Decimal(base), ZERO)

    paid_ahead = ("-51250.00", "53750.00", "-2500.00", "50000.00")
    stands(*paid_ahead)
    (out,) = told(made, "note_money_out")
    assert Decimal(str(out["amount"])) == Decimal("51250.00")

    # what reached the bank is said, for it is less than what is paid back
    _refund(made, "refund", "26875.00", advance=made.held.ids["advance"])
    refused(
        cast,
        "refunder",
        REFUNDER,
        _press(made, "refund", "supplier_refund", "record", ":unsaid"),
        "25625.00 must have reached the bank",
    )
    record = _press(made, "refund", "supplier_refund", "record", reaches_bank="yes")
    _twice(made, "refunder", REFUNDER, record)
    stands("-25625.00", "26875.00", "-1250.00", "25000.00")
    into = [x for x in told(made, "note_money_out") if x["incoming"]]
    assert [Decimal(str(x["amount"])) for x in into] == [Decimal("25625.00")]

    undo = back("Made-up: sent back")
    refused(
        cast,
        "advance undoer",
        ADVANCE_UNDOER,
        _press(made, "advance", "supplier_advance", "reverse", ":early", **undo),
        "Reverse the refund first",
    )
    refused(
        cast,
        "refunder",
        REFUNDER,
        _press(made, "refund", "supplier_refund", "reverse", ":unsaid", **undo),
        "Say whether the money left the bank",
    )
    never = undo | {"money_left": "no"}
    undone = _press(made, "refund", "supplier_refund", "reverse", **never)
    _twice(made, "refunder", REFUNDER, undone)
    stands(*paid_ahead)

    refused(
        cast,
        "advance undoer",
        ADVANCE_UNDOER,
        _press(made, "advance", "supplier_advance", "reverse", ":unsaid", **undo),
        "Say whether the money left the bank",
    )
    all_undone = _press(made, "advance", "supplier_advance", "reverse", **never)
    _twice(made, "advance undoer", ADVANCE_UNDOER, all_undone)
    stands("0", "0", "0", "0")
    assert len(told(made, "note_money_taken_back")) == 2


def test_one_advance_paid_twice_at_once_is_paid_once(cast: Cast) -> None:
    """No tax here, so that the two meet on the advance itself."""
    made = contractor(cast)
    our_bank(made, "one")
    _advance(made)
    first, second, waited = at_once(
        cast,
        Press("buyer", AHEAD, _press(made, "advance", "supplier_advance", "pay", "1")),
        Press("other", AHEAD, _press(made, "advance", "supplier_advance", "pay", "2")),
    )
    assert waited and first.error is None and met_it_done(second), second
    assert (_bank(made), made.stands("ahead")) == (
        Decimal("-53750.00"),
        Decimal("53750.00"),
    )
    assert len(told(made, "note_money_out")) == 1


def test_an_advance_with_a_used_reference_is_refused(cast: Cast) -> None:
    """One rule for payments and advances, met by the advance's own button."""
    made = contractor(cast, withheld=True)
    bill = typed_bill(made)
    ledger = our_bank(made, "one")
    prepared(made, bill, "10000.00", "part", paid_from_account=ledger)
    approved(made, "part")
    paid(made, "part")
    before = _bank(made), made.stands("wht")
    _advance(made, reference="ref-PART")
    pay = _press(made, "advance", "supplier_advance", "pay")
    refused(cast, "buyer", AHEAD, pay, "already used for")
    with cast.staff("buyer", AHEAD) as ctx:
        advance = ctx.db.get(SupplierAdvance, UUID(made.held.ids["advance"]))
        assert advance is not None and str(advance.status) == "draft"
        source = f"supplier_advance:{advance.number}"
    assert in_register(made, source) is None
    assert (_bank(made), made.stands("wht")) == before
    assert made.stands("ahead") == ZERO
    assert len(told(made, "note_money_out")) == 1  # the payment's


def test_an_advance_waits_for_the_answer_about_tax(cast: Cast) -> None:
    made = contractor(cast, withheld=True)
    our_bank(made, "one")
    _advance(made)
    _setting(cast, withholding.ANSWER, "not_said")
    pay = _press(made, "advance", "supplier_advance", "pay")
    refused(cast, "buyer", AHEAD, pay, "The company withholds tax from suppliers")
    assert (_bank(made), made.stands("ahead")) == (ZERO, ZERO)
    assert told(made, "note_money_out") == []
    _setting(cast, withholding.ANSWER, "yes")
    with cast.staff("buyer", AHEAD) as ctx:
        pay(ctx)
    assert (_bank(made), made.stands("ahead"), made.stands("wht")) == (
        Decimal("-51250.00"),
        Decimal("53750.00"),
        Decimal("-2500.00"),
    )


# --------------------------------------------------------- a refund of a credit


def _credit(made: Contractor) -> None:
    """10,000 of the paid bill's price given back, on a credit of its own."""
    with made.cast.staff("credit clerk", CREDITS) as ctx:
        make(
            ctx,
            made.held,
            f"{made.key}:credit",
            "credit",
            "supplier_credit",
            given={
                "supplier": str(made.person),
                "supplier_number": f"CN-{made.held.run[:6]}",
                "credited_on": today(),
                "bill": made.held.ids["bill"],
                "currency_code": "NGN",
                "liability_account": made.account("owed"),
                "explanation": "Made-up: a lower price",
            },
            lines={
                "supplier_credit_line": [
                    {
                        "description": "A lower price",
                        "credited": "1",
                        "unit_price": "10000.00",
                        "tax": "",
                        "tax_account": "",
                        "bill_line": "",
                        "expense_account": made.account("cost"),
                    }
                ]
            },
        )
    with made.cast.staff("credit clerk", CREDITS) as ctx:
        _press(made, "credit", "supplier_credit", "book")(ctx)


def _credited(cast: Cast) -> Contractor:
    """The bill paid whole from ``one``, and 10,000 of it credited since."""
    made = contractor(cast)
    bill = typed_bill(made)
    ledger = our_bank(made, "one")
    prepared(made, bill, "53750.00", "whole", paid_from_account=ledger)
    approved(made, "whole")
    paid(made, "whole")
    _credit(made)
    assert made.stands("owed") == Decimal("10000.00")
    return made


def test_a_refund_that_does_not_fit_is_refused(cast: Cast) -> None:
    made = _credited(cast)
    our_bank(made, "dollars", currency_code="USD")
    our_bank(made, "no ledger", cash_account_ref="")
    credit = {"credit": made.held.ids["credit"]}
    for number, (amount, given, said) in enumerate(
        (
            ("4000.00", {"received_into": ""}, "Choose the bank account"),
            (
                "4000.00",
                {"received_into": made.held.ids["dollars"]},
                "in another currency",
            ),
            (
                "4000.00",
                {"received_into": made.held.ids["no ledger"]},
                "names no account of the books",
            ),
            ("10000.01", {}, "more than is unused of the credit"),
            (
                "4000.00",
                {
                    "refunded_on": (
                        date.fromisoformat(today()) - timedelta(days=1)
                    ).isoformat()
                },
                "cannot come back before it went",
            ),
        )
    ):
        name = f"refund{number}"
        _refund(made, name, amount, **credit, **given)
        record = _press(made, name, "supplier_refund", "record")
        refused(cast, "refunder", REFUNDER, record, said)
    assert (_bank(made), made.stands("owed")) == (
        Decimal("-53750.00"),
        Decimal("10000.00"),
    )
    assert len(told(made, "note_money_out")) == 1  # the payment's


def test_one_refund_recorded_twice_at_once_comes_in_once(cast: Cast) -> None:
    made = _credited(cast)
    _refund(made, "refund", "4000.00", credit=made.held.ids["credit"])
    first, second, waited = at_once(
        cast,
        Press(
            "refunder",
            REFUNDER,
            _press(made, "refund", "supplier_refund", "record", "1"),
        ),
        Press(
            "other", REFUNDER, _press(made, "refund", "supplier_refund", "record", "2")
        ),
    )
    assert waited and first.error is None and met_it_done(second), second
    assert (_bank(made), made.stands("owed")) == (
        Decimal("-49750.00"),
        Decimal("6000.00"),
    )
    assert len(told(made, "note_money_out")) == 2


# ----------------------------------------------- VAT claimed at booking, for real


def _line(made: Contractor) -> str:
    """The bill's one booked line, as the register names it."""
    with made.cast.staff("booker", BOOKER) as ctx:
        line = ctx.db.scalars(
            select(SupplierInvoiceLine.id).where(
                SupplierInvoiceLine.tenant_id == ctx.tenant_id
            )
        ).one()
    return f"supplier_bill_line:{line}"


def _figures(made: Contractor) -> tuple[Decimal, Decimal, Decimal]:
    return made.stands("owed"), made.stands("cost"), made.stands("vat_in")


def test_vat_is_claimed_when_the_bill_is_booked_and_taken_back(cast: Cast) -> None:
    """The line says no tax: the supplier's usual 7.5% is proposed from Tax."""
    made = contractor(cast)
    typed_bill(made, book=False)
    _twice(made, "booker", BOOKER, _press(made, "bill", "supplier_bill", "book"))
    line = _line(made)
    assert in_register(made, line) == (Decimal("50000.00"), Decimal("3750.00"))
    assert _figures(made) == (
        Decimal("-53750.00"),
        Decimal("50000.00"),
        Decimal("3750.00"),
    )
    undo = _press(made, "bill", "supplier_bill", "reverse", **back("Typed twice"))
    _twice(made, "bill undoer", BILL_UNDOER, undo)
    assert in_register(made, line) == (ZERO, ZERO)
    assert _figures(made) == (ZERO, ZERO, ZERO)


def test_the_register_refuses_more_vat_than_the_rate_gives(cast: Cast) -> None:
    made = contractor(cast)
    typed_bill(
        made,
        line={"tax": "5000.00", "tax_account": made.account("vat_in")},
        book=False,
    )
    book = _press(made, "bill", "supplier_bill", "book")
    refused(cast, "booker", BOOKER, book, "the tax is more than its rate gives")
    assert _figures(made) == (ZERO, ZERO, ZERO)


def test_vat_that_is_not_deductible_is_cost_and_in_no_register(cast: Cast) -> None:
    made = contractor(cast)
    typed_bill(
        made,
        line={
            "tax": "3750.00",
            "tax_account": made.account("vat_in"),
            "tax_not_deductible": "true",
        },
    )
    assert in_register(made, _line(made)) is None
    assert _figures(made) == (Decimal("-53750.00"), Decimal("53750.00"), ZERO)


# ------------------------------------------- which bank account, and did it leave


def test_two_bank_accounts_on_one_ledger_account_are_told_apart(cast: Cast) -> None:
    made = contractor(cast)
    bill = typed_bill(made)
    ledger = our_bank(made, "one")
    our_bank(made, "two", cash_account_ref=ledger)
    prepared(made, bill, "1000.00", "part", paid_from_account=ledger)
    approved(made, "part")
    # with the reference the form opens with, and no bank account
    pay = _press(
        made, "part", "supplier_payment", "pay", ":unsaid", bank_reference="REF-part"
    )
    refused(cast, "payer", of(PAY_SUPPLIER), pay, "Several bank accounts")
    sheet = UUID(made.held.ids["part"])

    def offered(asked: Suggested) -> list[str]:
        with cast.staff("payer", of(PAY_SUPPLIER)) as ctx:
            assert ctx.db.get(SupplierPaymentSheet, sheet) is not None
            return [x.value for x in asked.of(ctx, sheet)]

    ours = {made.held.ids["one"], made.held.ids["two"]}
    assert set(offered(SHEET_WHICH["bank_account"])) == ours
    assert offered(SHEET_LEFT["money_left"]) == []
    paid(made, "part", bank_account=made.held.ids["two"])
    (out,) = told(made, "note_money_out")
    assert out["account_id"] == made.held.ids["two"]
    # no line of the bank is near it: "never left" is proposed
    assert offered(SHEET_LEFT["money_left"]) == ["no", "yes"]
