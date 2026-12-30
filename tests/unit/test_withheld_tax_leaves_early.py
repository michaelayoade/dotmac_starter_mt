"""Tax withheld is worked out for the planned day of a payment and taken out on
that day until the money leaves. It may leave earlier. Made-up figures: 1,000.00
at 10%, planned for 10 July, the money left on 8 July. Written new, not run.

    10 July   +100.00 worked out, -100.00 not paid yet    0.00
     8 July   +100.00 the money left                    100.00
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_tax import TaxRuleViolation, determine_tax_set
from dotmac_tax.charged import count_charged_again, take_back_charged
from dotmac_tax.models import TaxDeterminationSet
from sqlalchemy import select

from tests.unit import test_tax_service as tax_helpers

db = tax_helpers.db

NOW = tax_helpers.NOW
PLANNED, LEFT = date(2026, 7, 10), date(2026, 7, 8)


def _withheld(db) -> UUID:
    """The company; one payment's tax is worked out for the planned day."""
    tenant = tax_helpers._tenant(db)
    _, jurisdiction, code = tax_helpers._masters(db, tenant.id)
    tax_helpers._rule(db, tenant.id, code, side="withholding")
    fact = tax_helpers._fact(jurisdiction, side="withholding")
    assert (fact.occurred_on, fact.source_ref) == (PLANNED, "invoice:1")
    determine_tax_set(db, tenant_id=tenant.id, fact=fact, determined_at=NOW)
    return tenant.id


def _taken(db, company: UUID, once_ref: str, day: date) -> None:
    take_back_charged(
        db,
        tenant_id=company,
        source_ref="invoice:1",
        once_ref=once_ref,
        day=day,
        now=NOW,
    )


def _again(db, company: UUID, once_ref: str, day: date, **said: bool) -> None:
    count_charged_again(
        db,
        tenant_id=company,
        source_ref="invoice:1",
        once_ref=once_ref,
        day=day,
        now=NOW,
        **said,
    )


def _by_day(db, company: UUID) -> dict[date, Decimal]:
    out: dict[date, Decimal] = defaultdict(Decimal)
    for row in db.scalars(
        select(TaxDeterminationSet).where(TaxDeterminationSet.tenant_id == company)
    ):
        out[row.occurred_on] += -row.tax_amount if row.takes_back_id else row.tax_amount
    return dict(out)


def test_it_counts_on_the_day_the_money_left_and_no_day_gets_a_minus(db) -> None:
    company = _withheld(db)
    _taken(db, company, "unpaid", PLANNED)
    assert _by_day(db, company) == {PLANNED: Decimal(0)}
    for _ in range(2):  # said twice: once
        _again(db, company, "unpaid", LEFT, was_unpaid=True)
    assert _by_day(db, company) == {PLANNED: Decimal(0), LEFT: Decimal("100.00")}


def test_who_does_not_say_it_was_unpaid_keeps_the_rule_of_a_credit_note(db) -> None:
    company = _withheld(db)
    _taken(db, company, "credit note", PLANNED)
    with pytest.raises(TaxRuleViolation, match="before it was taken"):
        _again(db, company, "credit note", LEFT)
    assert _by_day(db, company) == {PLANNED: Decimal(0)}


def test_what_was_taken_out_on_another_day_is_never_undone_before_it(db) -> None:
    """It counted from 10 to 12 July; undone on the 11th, July 12 had a minus."""
    company = _withheld(db)
    later, between = date(2026, 7, 12), date(2026, 7, 11)
    _taken(db, company, "refund", later)
    with pytest.raises(TaxRuleViolation, match="before it was taken"):
        _again(db, company, "refund", between, was_unpaid=True)
    assert _by_day(db, company) == {
        PLANNED: Decimal("100.00"),
        later: Decimal("-100.00"),
    }
