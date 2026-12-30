"""An approval taken back while the bill is booked, and "It is this booked
bill". Written, never run.

FOR THE HEAD WITH build/visits-two-apps-1-repairs 55dfd90f6: the repairs of
D-1041, D-1044 and D-1045 are there and not in the base these files were written
on. Without them every case here fails; the fields "how you know" and "why it
was not this bill" and the press "It was not this bill" do not exist.

Rules, and what must stand in the tables:
- D-1041: a booked bill never stands over an amount that is no longer approved,
  also where the take back and "Book" are pressed in the same moment;
- D-1044: a bill credited in full has paid nobody; a visit whose approval is
  gone is not said paid; "It was not this bill" sets the visit aside for a
  person and posts nothing; two visits can't both be said paid by a bill that is
  for one;
- D-1045: a bill said to have paid one visit, with more left on it, is still
  asked about before the contractor's other visit is booked.

Modules: work orders, payables, tax, accounting.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_accounting.models import JournalLine
from dotmac_payables.records import SupplierBill, SupplierVisit
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import func, select

from tests.database_cases.shared import Press, at_once, every_right, needs, refused
from tests.database_cases.visit_bills import (
    BILLER,
    BOOKER,
    SENDER,
    Contractor,
    approval,
    approved_visit,
    billed_on_live,
    book,
    contractor,
    drafted,
    register_row,
    status_of,
)
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import APPROVE_VISIT, TYPE_BILL, of

CREDITS = frozenset(
    {
        "accounting.account.read",
        "payables.supplier_bill.read",
        "payables.supplier_credit.read",
        "payables.supplier_credit.change",
        "payables.supplier_credit_line.change",
        "payables.supplier_credit.book",
    }
)


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("work_orders", "payables", "tax", "accounting")


def _typed_bill(made: Contractor, price: str) -> UUID:
    """The contractor's own bill, typed and booked, naming no visit."""
    held = Held()
    key = f"{made.key}:typed"
    with made.cast.staff("bill clerk", of(TYPE_BILL)) as ctx:
        make(
            ctx,
            held,
            key,
            "typed",
            "supplier_bill",
            given={
                "supplier": str(made.person),
                "supplier_number": f"OLD-{made.held.run[:8]}",
                "liability_account": made.account("owed"),
            },
            lines={
                "supplier_bill_line": [
                    {
                        "description": "Made-up work",
                        "billed": "1",
                        "unit_price": price,
                        "tax": "0",
                        "expense_account": made.account("cost"),
                    }
                ]
            },
        )
    bill = UUID(held.ids["typed"])
    with made.cast.staff("booker", BOOKER) as ctx:
        book(made, ctx, bill)
    return bill


def _credit_in_full(made: Contractor, bill: UUID, price: str) -> None:
    held = Held()
    with made.cast.staff("credit clerk", CREDITS) as ctx:
        make(
            ctx,
            held,
            f"{made.key}:credit",
            "credit",
            "supplier_credit",
            given={
                "supplier": str(made.person),
                "supplier_number": f"CN-{made.held.run[:8]}",
                "credited_on": ctx.now.date().isoformat(),
                "bill": str(bill),
                "currency_code": "NGN",
                "liability_account": made.account("owed"),
                "explanation": "Made-up: all of it",
            },
            lines={
                "supplier_credit_line": [
                    {
                        "description": "Made-up",
                        "credited": "1",
                        "unit_price": price,
                        "tax": "0",
                        "expense_account": made.account("cost"),
                    }
                ]
            },
        )
    with made.cast.staff("credit clerk", CREDITS) as ctx:
        act(
            ctx,
            held,
            f"{made.key}:credit:book",
            "credit",
            "supplier_credit",
            "book",
        )


def _said(made: Contractor, ctx, visit: UUID, bill: UUID, number: str = "1") -> None:  # type: ignore[no-untyped-def]
    """ "It is this booked bill" on the visit's line."""
    carry_out(
        ctx,
        SupplierVisit,
        "this_booked_bill",
        register_row(ctx, visit).id,
        key=f"{made.key}:said:{visit}:{number}",
        values={"bill": str(bill), "how_known": "Made-up reason"},
    )


def _not_this_bill(made: Contractor, ctx, visit: UUID, number: str = "1") -> None:  # type: ignore[no-untyped-def]
    carry_out(
        ctx,
        SupplierVisit,
        "not_this_bill",
        register_row(ctx, visit).id,
        key=f"{made.key}:not:{visit}:{number}",
        values={"wrong_because": "Made-up reason"},
    )


def _read_register(made: Contractor) -> None:
    made.cast.run_job("payables", "visit_register")


def _lines_posted(made: Contractor) -> int:
    with made.cast.staff("accounts", frozenset({"accounting.account.read"})) as ctx:
        return ctx.db.scalar(
            select(func.count())
            .select_from(JournalLine)
            .where(JournalLine.tenant_id == ctx.tenant_id)
        )


@pytest.mark.parametrize("press", ["take_back_approval", "take_back_earning"])
@pytest.mark.parametrize("order", ["book first", "take back first"])
def test_taking_back_and_booking_at_once(cast: Cast, press: str, order: str) -> None:
    """D-1041."""
    made = contractor(cast)
    visit = approved_visit(made)
    with cast.staff("supervisor", of(APPROVE_VISIT)) as ctx:
        carry_out(ctx, WorkOrder, "approve", visit, key=f"{made.key}:approve-visit")
    bill = drafted(made, visit)

    def take_back(ctx):  # type: ignore[no-untyped-def]
        carry_out(
            ctx,
            WorkOrder,
            press,
            visit,
            key=f"{made.key}:{press}",
            reason="Made-up reason",
        )

    taker = Press(every_right(cast), SENDER, take_back)
    cast.person("booker")
    booker = Press("booker", BOOKER, lambda ctx: book(made, ctx, bill))
    presses = (booker, taker) if order == "book first" else (taker, booker)
    first, second, waited = at_once(cast, *presses)
    assert waited, "the two never met: nothing is proven"
    assert first.error is None, first.error
    booked = status_of(made, bill) == "booked"
    approved = approval(made, visit)[1]
    assert approved or not booked, "a booked bill over an approval that is gone"
    if order == "book first":
        assert booked and approved
    else:
        assert second.error is not None and not booked, second


def test_a_bill_credited_in_full_has_paid_nobody(cast: Cast) -> None:
    """D-1044."""
    made = contractor(cast)
    typed = _typed_bill(made, "20000.00")
    _credit_in_full(made, typed, "20000.00")
    visit = approved_visit(made)
    _read_register(made)
    refused(
        cast,
        "biller",
        BILLER,
        lambda ctx: _said(made, ctx, visit, typed),
        "for less than the visits",
    )
    assert billed_on_live(made, visit)[0] is None


def test_a_visit_whose_approval_is_gone_is_not_said_paid(cast: Cast) -> None:
    """D-1044: the register was read before the amount was taken back."""
    made = contractor(cast)
    typed = _typed_bill(made, "20000.00")
    visit = approved_visit(made)
    _read_register(made)
    with cast.staff(every_right(cast), SENDER) as ctx:
        carry_out(
            ctx,
            WorkOrder,
            "take_back_earning",
            visit,
            key=f"{made.key}:back",
            reason="Made-up reason",
        )
    refused(
        cast,
        "biller",
        BILLER,
        lambda ctx: _said(made, ctx, visit, typed),
        "changed",
    )


def test_it_was_not_this_bill(cast: Cast) -> None:
    """D-1044: taken back once, posting nothing."""
    made = contractor(cast)
    typed = _typed_bill(made, "20000.00")
    visit = approved_visit(made)
    _read_register(made)
    with cast.staff("biller", BILLER) as ctx:
        _said(made, ctx, visit, typed)
    assert billed_on_live(made, visit)[:2] == (typed, "billed")
    posted = _lines_posted(made)
    cast.person("biller")
    cast.person("second biller")
    first, second, waited = at_once(
        cast,
        Press("biller", BILLER, lambda ctx: _not_this_bill(made, ctx, visit, "1")),
        Press(
            "second biller",
            BILLER,
            lambda ctx: _not_this_bill(made, ctx, visit, "2"),
        ),
    )
    assert waited, "the two never met: nothing is proven"
    assert first.error is None and second.error is not None, (first, second)
    assert billed_on_live(made, visit)[:2] == (None, "set_aside")
    assert status_of(made, typed) == "booked"
    assert _lines_posted(made) == posted, "a label was corrected, not the books"


def test_two_visits_said_paid_by_a_bill_for_one_at_once(cast: Cast) -> None:
    """D-1044 with two people: the bill is for 10,000, each visit too."""
    made = contractor(cast)
    typed = _typed_bill(made, "10000.00")
    one = approved_visit(made, "one")
    two = approved_visit(made, "two")
    _read_register(made)
    cast.person("biller")
    cast.person("second biller")
    first, second, waited = at_once(
        cast,
        Press("biller", BILLER, lambda ctx: _said(made, ctx, one, typed)),
        Press("second biller", BILLER, lambda ctx: _said(made, ctx, two, typed)),
    )
    assert waited, "the two never met: nothing is proven"
    assert first.error is None and second.error is not None, (first, second)
    assert billed_on_live(made, two)[0] is None


def test_the_rest_of_an_earlier_bill_is_still_asked_about(cast: Cast) -> None:
    """D-1045: one bill of 20,000 paid visits A and B; somebody says it for A."""
    made = contractor(cast)
    typed = _typed_bill(made, "20000.00")
    one = approved_visit(made, "one")
    two = approved_visit(made, "two")
    _read_register(made)
    with cast.staff("biller", BILLER) as ctx:
        _said(made, ctx, one, typed)
    sheet = drafted(made, two, "sheet:two")
    refused(
        cast,
        "booker",
        BOOKER,
        lambda ctx: book(made, ctx, sheet),
        "since these visits",
    )
    assert status_of(made, sheet) == "draft"
    assert billed_on_live(made, two)[2] == Decimal("10000.00")
    # and B said to be paid by the same bill leaves nothing to ask
    with cast.staff("biller", BILLER) as ctx:
        _said(made, ctx, two, typed)
    assert billed_on_live(made, two)[:2] == (typed, "billed")


def test_a_visit_on_a_draft_of_their_invoice_is_taken_off_first(cast: Cast) -> None:
    """D-1045."""
    made = contractor(cast)
    typed = _typed_bill(made, "20000.00")
    visit = approved_visit(made)
    sheet = drafted(made, visit)
    with cast.staff("biller", BILLER) as ctx:
        carry_out(
            ctx,
            SupplierBill,
            "their_invoice",
            sheet,
            key=f"{made.key}:theirs",
            values={
                "their_number": f"THEIR-{made.held.run[:8]}",
                "their_date": ctx.now.date().isoformat(),
            },
        )
    refused(
        cast,
        "biller",
        BILLER,
        lambda ctx: _said(made, ctx, visit, typed),
        "on a draft of their invoice",
    )
    assert billed_on_live(made, visit)[0] == sheet
