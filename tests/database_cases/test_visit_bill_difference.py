"""Their invoice after our sheet, and an approved amount under a bill. Written,
never run.

Rules, and what must stand in the tables:
- D-888: where the tax of a bill is claimed only when it is paid, their invoice
  for a visit on our booked sheet can still be booked, paid or not: the sheet
  takes its own credit, only the paid rest comes onto their bill, and after the
  last payment the tax is claimed once and nothing waits;
- D-889: tax withheld when their bill is paid is worked out on what the sheet's
  payment didn't withhold on already;
- "Bill the difference" pressed twice at once makes one bill;
- D-1012: "Not good, send back" asks the bill. Booked: refused, the amount
  stays approved. On our untouched draft: the line leaves, and the amount
  approved anew is what is billed. With "Book" in the same moment, one of the two
  is refused.

Modules: work orders, payables, tax, accounting. Nothing is a stand-in but the
people. Switched on by the fixture: billing of approved visits, booking our own
sheet; where named, deferred tax and withholding.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from dotmac_payables import visits
from dotmac_payables.records import SupplierBill
from dotmac_work_orders.models import WorkOrder

from tests.database_cases.shared import Press, at_once, every_right, needs, refused
from tests.database_cases.visit_bills import (
    BILLER,
    BOOKER,
    SENDER,
    Contractor,
    _setting,
    approval,
    approve_amount,
    approved_visit,
    billed_on_live,
    book,
    book_difference,
    booked_sheet,
    contractor,
    drafted,
    owed_on,
    pay_bill,
    say_amount,
    status_of,
    their_invoice_after,
)
from tests.scenarios.journey import carry_out
from tests.scenarios.people import Cast

ZERO = Decimal(0)
VAT = Decimal("750.00")


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("work_orders", "payables", "tax", "accounting")


def _send_back(made: Contractor, ctx, visit, key: str) -> None:  # type: ignore[no-untyped-def]
    carry_out(
        ctx,
        WorkOrder,
        "send_back",
        visit,
        key=f"{made.key}:{key}",
        reason="Made-up: not good",
    )


@pytest.mark.parametrize("sheet_paid", [False, True], ids=["unpaid", "paid"])
def test_their_invoice_where_tax_waits_for_payment(
    cast: Cast, sheet_paid: bool
) -> None:
    """D-888."""
    made = contractor(cast, deferred=True)
    visit = approved_visit(made)
    sheet = booked_sheet(made, visit)
    if sheet_paid:
        pay_bill(made, sheet, "10000.00", "pay-sheet")
    theirs, credit = their_invoice_after(made, sheet)
    book_difference(made, theirs, credit)
    assert status_of(made, theirs) == "booked"
    rest = VAT if sheet_paid else Decimal("10750.00")
    assert (owed_on(made, sheet), owed_on(made, theirs)) == (ZERO, rest)
    pay_bill(made, theirs, str(rest), "pay-theirs")
    assert made.stands("vat_in") == VAT, "the input tax is not claimed once"
    assert made.stands("vat_waits") == ZERO
    assert made.stands("cost") == Decimal("10000.00"), "the visit's cost twice"
    assert made.stands("owed") == ZERO
    assert made.stands("bank") == Decimal("-10750.00")


@pytest.mark.parametrize(
    ("net", "tax", "rest", "more"),
    [
        ("10000.00", "750.00", "750.00", "0"),
        ("10500.00", "787.50", "1287.50", "25.00"),
    ],
    ids=["same amount", "500 more"],
)
def test_nothing_is_withheld_twice(
    cast: Cast, net: str, tax: str, rest: str, more: str
) -> None:
    """D-889: 500 was withheld when the sheet was paid."""
    made = contractor(cast, withheld=True)
    _setting(cast, visits.VISIT_TOLERANCE, "10")
    visit = approved_visit(made)
    sheet = booked_sheet(made, visit)
    assert pay_bill(made, sheet, "10000.00", "pay-sheet") == Decimal("500.00")
    theirs, credit = their_invoice_after(made, sheet, net=net, tax=tax)
    book_difference(made, theirs, credit)
    assert owed_on(made, theirs) == Decimal(rest)
    assert pay_bill(made, theirs, rest, "pay-theirs") == Decimal(more)
    assert abs(made.stands("wht")) == Decimal("500.00") + Decimal(more)


def test_an_unpaid_sheet_leaves_the_withholding_on_their_bill(cast: Cast) -> None:
    """D-889's other side: nothing was withheld yet, so all of it is."""
    made = contractor(cast, withheld=True)
    visit = approved_visit(made)
    sheet = booked_sheet(made, visit)
    theirs, credit = their_invoice_after(made, sheet)
    book_difference(made, theirs, credit)
    assert pay_bill(made, theirs, "10750.00", "pay-theirs") == Decimal("500.00")


def test_the_difference_billed_twice_at_once(cast: Cast) -> None:
    made = contractor(cast)
    visit = approved_visit(made)
    sheet = booked_sheet(made, visit)

    def press(number: str):  # type: ignore[no-untyped-def]
        def work(ctx):  # type: ignore[no-untyped-def]
            carry_out(
                ctx,
                SupplierBill,
                "bill_difference",
                sheet,
                key=f"{made.key}:difference:{number}",
                values={
                    "their_number": f"THEIR-{number}",
                    "their_date": ctx.now.date().isoformat(),
                    "their_net": "10000.00",
                    "their_tax": "750.00",
                },
            )

        return work

    cast.person("biller")
    cast.person("second biller")
    first, second, waited = at_once(
        cast,
        Press("biller", BILLER, press("1")),
        Press("second biller", BILLER, press("2")),
    )
    assert waited, "the two never met: nothing is proven"
    assert first.error is None and second.error is not None, (first, second)


def test_a_booked_visit_is_not_sent_back(cast: Cast) -> None:
    """D-1012."""
    made = contractor(cast)
    visit = approved_visit(made)
    sheet = booked_sheet(made, visit)
    refused(
        cast,
        every_right(cast),
        SENDER,
        lambda ctx: _send_back(made, ctx, visit, "back"),
        "reverse that bill first",
    )
    assert approval(made, visit) == (Decimal("10000.00"), True)
    assert billed_on_live(made, visit) == (sheet, "billed", Decimal("10000.00"))


def test_sent_back_off_our_draft_and_billed_at_the_new_amount(cast: Cast) -> None:
    """D-1012: before booking, the new amount is the one billed."""
    made = contractor(cast)
    visit = approved_visit(made)
    drafted(made, visit)
    with cast.staff(every_right(cast), SENDER) as ctx:
        _send_back(made, ctx, visit, "back")
    assert billed_on_live(made, visit)[0] is None
    for step in ("start", "complete"):
        with cast.staff("dispatch", SENDER) as ctx:
            carry_out(
                ctx, WorkOrder, step, visit, key=f"{made.key}:{step}:2", values={}
            )
    say_amount(made, visit, "15000.00", f"{made.key}:amount:2")
    approve_amount(made, visit, f"{made.key}:approve:2")
    new = drafted(made, visit, "sheet:2")  # our draft may be the same one
    assert billed_on_live(made, visit) == (new, "drafted", Decimal("15000.00"))


@pytest.mark.parametrize("order", ["book first", "send back first"])
def test_send_back_and_book_at_once(cast: Cast, order: str) -> None:
    """D-1012 with two people."""
    made = contractor(cast)
    visit = approved_visit(made)
    bill = drafted(made, visit)
    sender = Press(
        every_right(cast), SENDER, lambda ctx: _send_back(made, ctx, visit, "back")
    )
    cast.person("booker")
    booker = Press("booker", BOOKER, lambda ctx: book(made, ctx, bill))
    presses = (booker, sender) if order == "book first" else (sender, booker)
    first, second, waited = at_once(cast, *presses)
    assert waited, "the two never met: nothing is proven"
    assert first.error is None and second.error is not None, (first, second)
    booked = order == "book first"
    assert (status_of(made, bill) == "booked") is booked
    assert approval(made, visit)[1] is booked
