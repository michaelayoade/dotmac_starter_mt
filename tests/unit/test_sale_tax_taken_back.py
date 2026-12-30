"""A void or a credit note takes its tax out of the register, and the books and
the register say the same figure. Made-up figures, by hand, 10%:

    two charges: taxed 100.00 + 10.00, and 50.00 + 5.00
    credit of 75.00 before tax with 7.50 tax: 5.00 and 2.50; base 50.00 and 25.00
    credit of the second line 25.00 + 2.50 first: only the second charge

Written, not run. Not covered: the whole road from an invoice on PostgreSQL.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_billing import tax_back
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.tax_link import _TaxRegister
from dotmac_kernel.money import Money
from dotmac_tax import (
    TaxCommercialSourceV1,
    TaxFact,
    TaxFactV2,
    TaxRuleInputV2,
    TaxRuleViolation,
    determine_tax_set_v2,
    ensure_tax_rule_v2_in_transaction,
)
from dotmac_tax.models import TaxDeterminationSet
from sqlalchemy import select

from tests.unit import test_tax_service as tax_helpers

db = tax_helpers.db

D = Decimal


def _left() -> tax_back._Left:
    sales = [
        tax_back._Sale(
            uuid4(),
            uuid4(),
            "standard",
            uuid4(),
            D(base),
            D(tax),
            uuid4(),
            uuid4(),
            1,
            D("0.1"),
        )
        for base, tax in (("100.00", "10.00"), ("50.00", "5.00"))
    ]
    return tax_back._fresh(sales, 2)


def test_a_part_is_shared_by_what_is_left() -> None:
    left = _left()
    bases, taxes = left.take(D("75.00"), {"standard": D("7.50")}, None)
    assert list(taxes.values()) == [D("5.00"), D("2.50")]
    assert list(bases.values()) == [D("50.00"), D("25.00")]
    left.move((bases, taxes), 1)
    assert left.tax == [D("5.00"), D("2.50")]
    # the rest, to the last unit
    assert sum(left.take(D("75.00"), {"standard": D("7.50")}, None)[1].values()) == D(
        "7.50"
    )


def test_a_credited_line_takes_its_own_first_and_no_more_than_is_left() -> None:
    left = _left()
    second = left.sales[1].obligation
    _, taxes = left.take(D("25.00"), {"standard": D("2.50")}, second)
    assert list(taxes.values()) == [D("0"), D("2.50")]
    with pytest.raises(BillingRuleViolation, match="more tax"):
        left.take(D("1.00"), {"standard": D("15.01")}, None)


def test_uneven_shares_add_up() -> None:
    out = tax_back._spread(D("0.02"), {key: D("0.01") for key in "abc"}, set(), 2)
    assert sum(out.values()) == D("0.02") and max(out.values()) == D("0.01")


def _register(db, tenant_id) -> Decimal:
    rows = db.scalars(
        select(TaxDeterminationSet).where(TaxDeterminationSet.tenant_id == tenant_id)
    ).all()
    return sum(
        (-row.tax_amount if row.takes_back_id else row.tax_amount for row in rows),
        D(0),
    )


def test_the_register_nets_and_a_bill_again_needs_a_new_version(db) -> None:
    tenant = tax_helpers._tenant(db)
    _, jurisdiction, code = tax_helpers._masters(db, tenant.id)
    today = tax_helpers.NOW.date()
    ensure_tax_rule_v2_in_transaction(
        db,
        tenant_id=tenant.id,
        command=TaxRuleInputV2(
            tax_code_id=code.id,
            version=1,
            effective_from=date(today.year, 1, 1),
            effective_to=None,
            priority=10,
            fact_kind="invoice",
            recognition_basis_code="issued",
            transaction_side="output",
            calculation_method="percentage",
            rate=D("0.1"),
            fixed_amount=None,
            inclusive=False,
            recoverable_rate=D(0),
            calculation_sequence=100,
            calculation_base_code="source_amount",
            dependency_policy=None,
        ),
    )

    def sale(version: str):
        fact = TaxFact(
            jurisdiction.id,
            today,
            "invoice",
            "issued",
            "output",
            Money.of("100.00", tax_helpers.NGN),
            "made-up:charge",
            version,
            "made-up",
        )
        source = TaxFactV2(fact, TaxCommercialSourceV1("made-up:charge", version))
        return determine_tax_set_v2(
            db, tenant_id=tenant.id, fact=source, determined_at=tax_helpers.NOW
        )

    def money(value: str) -> Money:
        return Money.of(value, tax_helpers.NGN)

    first = sale("1")
    credit = uuid4().hex
    _TaxRegister().take(
        db,
        tenant.id,
        credit,
        today,
        ((first.id, ((code.id, money("40.00"), money("4.00")),)),),
    )
    assert _register(db, tenant.id) == D("6.00")
    _TaxRegister().again(db, tenant.id, credit, today + timedelta(1), (first.id,))
    assert _register(db, tenant.id) == D("10.00")
    void = uuid4().hex
    _TaxRegister().take(db, tenant.id, void, today, ((first.id, None),))
    assert _register(db, tenant.id) == D("0")

    # the same charge asked again under the same name gets the old sale back,
    # which is already taken back: an owner billing again gives a new version
    assert sale("1").id == first.id
    assert _register(db, tenant.id) == D("0")
    second = sale("1.1")
    assert second.id != first.id
    assert _register(db, tenant.id) == D("10.00")
    with pytest.raises(TaxRuleViolation):
        _TaxRegister().take(
            db,
            tenant.id,
            uuid4().hex,
            today,
            ((second.id, ((code.id, money("100.00"), money("10.01")),)),),
        )
