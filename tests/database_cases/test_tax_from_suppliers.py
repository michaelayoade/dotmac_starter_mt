"""The question about withholding tax from suppliers (D-2164), on a real
database. Written, never run.

The figures are worked out by hand in the note starter-payables-alone, "BUILD",
table A: 5% of the part without VAT of what is paid."""

from __future__ import annotations

from decimal import Decimal

import pytest
from dotmac_payables import withholding
from dotmac_payables.models import SupplierPayment
from dotmac_payables.withholding import why_not_as_approved
from sqlalchemy import select

from tests.database_cases.shared import Press, at_once, met_it_done, needs, refused
from tests.database_cases.supplier_money import (
    approved,
    books,
    cancelled,
    kept_on,
    paid,
    payment_of,
    prepared,
    taken_back,
    typed_bill,
)
from tests.database_cases.visit_bills import _setting, contractor, owed_on
from tests.scenarios.journey import act
from tests.scenarios.people import Cast
from tests.scenarios.roles import APPROVE_PAYMENT, PAY_SUPPLIER, of
from tests.scenarios.supplying import approve_payment, by_hand

ZERO = Decimal(0)


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("payables", "tax", "accounting", "banking")


def test_paid_in_part_taken_back_and_paid_in_full(cast: Cast) -> None:
    """P, R and Q of table A."""
    made = contractor(cast, withheld=True)
    bill = typed_bill(made)
    assert books(made) == (Decimal("-53750.00"), ZERO, ZERO)

    prepared(made, bill, "30000.00", "part")
    approved(made, "part")
    kept = kept_on(made, "part")
    assert (kept.withholding_answer, kept.withholding_base) == (
        "yes",
        Decimal("27906.98"),
    )
    assert kept.withholding_authority is not None
    assert (kept.wht_amount, kept.net_amount) == (
        Decimal("1395.35"),
        Decimal("28604.65"),
    )
    paid(made, "part")
    part = (Decimal("-23750.00"), Decimal("-28604.65"), Decimal("-1395.35"))
    assert books(made) == part

    taken_back(made, "part")
    assert books(made) == (Decimal("-53750.00"), ZERO, ZERO)
    assert owed_on(made, bill) == Decimal("53750.00")

    prepared(made, bill, "53750.00", "whole")
    approved(made, "whole")
    paid(made, "whole")
    assert books(made) == (ZERO, Decimal("-51250.00"), Decimal("-2500.00"))


def test_three_parts_keep_back_a_kobo_more_than_one(cast: Cast) -> None:
    """465.12 + 465.12 + 1,569.77 = 2,500.01: each part is rounded by itself, as
    Tax does today. Named here, so that a change of it is seen."""
    made = contractor(cast, withheld=True)
    bill = typed_bill(made)
    kept = []
    for number, amount in enumerate(("10000.00", "10000.00", "33750.00")):
        name = f"part{number}"
        prepared(made, bill, amount, name)
        approved(made, name)
        paid(made, name)
        kept.append(kept_on(made, name).wht_amount)
    assert kept == [Decimal("465.12"), Decimal("465.12"), Decimal("1569.77")]
    assert books(made) == (ZERO, Decimal("-51249.99"), Decimal("-2500.01"))


def test_unanswered_nothing_is_approved_and_answered_it_is(cast: Cast) -> None:
    made = contractor(cast)
    bill = typed_bill(made)
    prepared(made, bill, "53750.00", "whole")
    _setting(cast, withholding.ANSWER, "not_said")

    def press(ctx) -> None:  # type: ignore[no-untyped-def]
        approve_payment(ctx, made.held, f"{made.key}:unanswered", "whole")

    refused(
        cast,
        "payment approver",
        of(APPROVE_PAYMENT),
        press,
        "The company withholds tax from suppliers",
    )
    _setting(cast, withholding.ANSWER, "yes")
    refused(
        cast,
        "payment approver",
        of(APPROVE_PAYMENT),
        press,
        "The authority tax is withheld for",
    )
    _setting(cast, withholding.ANSWER, "no")
    approved(made, "whole")
    kept = kept_on(made, "whole")
    assert (kept.withholding_answer, kept.withholding_authority) == ("no", None)
    assert (kept.wht_amount, kept.withholding_base) == (ZERO, None)
    paid(made, "whole")
    assert books(made) == (ZERO, Decimal("-53750.00"), ZERO)


def test_the_answer_changed_between_approval_and_paying(cast: Cast) -> None:
    """It does not leave. A bank file asks the same function when it is made and
    when it is taken (unit case beside it); prepared again it is paid."""
    made = contractor(cast, withheld=True)
    bill = typed_bill(made)
    prepared(made, bill, "53750.00", "first")
    approved(made, "first")
    _setting(cast, withholding.ANSWER, "no")

    def press(ctx) -> None:  # type: ignore[no-untyped-def]
        act(
            ctx,
            made.held,
            f"{made.key}:changed",
            "first",
            "supplier_payment",
            "pay",
            values=by_hand(ctx, made.held, "first"),
        )

    refused(cast, "payer", of(PAY_SUPPLIER), press, "cancel it and prepare it again")
    assert books(made) == (Decimal("-53750.00"), ZERO, ZERO)
    with cast.staff("payer", of(PAY_SUPPLIER)) as ctx:
        payment = ctx.db.get(SupplierPayment, payment_of(made, "first"))
        assert payment is not None
        assert "prepare it again" in why_not_as_approved(ctx.db, payment)
    cancelled(made, "first")
    prepared(made, bill, "53750.00", "second")
    approved(made, "second")
    paid(made, "second")
    assert books(made) == (ZERO, Decimal("-53750.00"), ZERO)


def test_two_approve_at_once_and_one_payment_is_made(cast: Cast) -> None:
    made = contractor(cast, withheld=True)
    bill = typed_bill(made)
    prepared(made, bill, "30000.00", "part")

    def press(key: str):  # type: ignore[no-untyped-def]
        def work(ctx) -> None:  # type: ignore[no-untyped-def]
            approve_payment(ctx, made.held, f"{made.key}:{key}", "part")

        return work

    rights = of(APPROVE_PAYMENT)
    first, second, waited = at_once(
        cast,
        Press("payment approver", rights, press("one")),
        Press("other approver", rights, press("two")),
    )
    assert waited and first.error is None and met_it_done(second), second
    with cast.staff("payer", of(PAY_SUPPLIER)) as ctx:
        kept = ctx.db.scalars(
            select(SupplierPayment.wht_amount).where(
                SupplierPayment.tenant_id == ctx.tenant_id
            )
        ).all()
    assert kept == [Decimal("1395.35")]
    paid(made, "part")
    assert books(made)[2] == Decimal("-1395.35")
