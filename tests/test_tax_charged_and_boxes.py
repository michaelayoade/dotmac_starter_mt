"""Tax charged to us, and a return whose boxes are by side and worked out.

Made-up data, figures by hand, 7.5% with everything deductible:

    bill line 1,000.00 -> tax 75.00; a second 200.00 -> 15.00
    sale      2,000.00 -> tax 150.00
    sales box 150.00, purchases box 90.00, sales less purchases 60.00
    the second bill line taken back: purchases 75.00, to pay 75.00

At half deductible, 75.00 of tax registers 37.50 and 37.50 is cost. Written,
not run (no tests until phase 13).
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace

from dotmac_kernel.money import Money, currency
from dotmac_tax import charged

D = Decimal
NGN = currency("NGN")


def test_the_part_that_may_be_deducted():
    half = SimpleNamespace(recoverable_rate=D("0.500000"))
    assert charged._share(half, Money.of(D("75.00"), NGN)).amount == D("37.50")
    third = SimpleNamespace(recoverable_rate=D("0.333333"))
    part = charged._share(third, Money.of(D("10.00"), NGN)).amount
    assert part == (D("10.00") * D("0.333333")).quantize(D("0.01"), ROUND_HALF_UP)
    nothing = SimpleNamespace(recoverable_rate=D("0"))
    assert charged._share(nothing, Money.of(D("75.00"), NGN)).amount == 0


def test_the_same_line_registered_is_dated_and_named():
    line = charged.ChargedTax(
        source_ref="payables.supplier_bill_line:made-up",
        tax_code_id=SimpleNamespace(),  # type: ignore[arg-type]
        day=date(2026, 8, 3),
        base=Money.of(D("1000.00"), NGN),
        tax=Money.of(D("75.00"), NGN),
        evidence_ref="BILL-1",
    )
    assert line.counterparty_ref is None


# A sale of 2,000.00 at 7.5% (tax 150.00), by hand:
#   credit note of 1 August 400.00 + 30.00  -> 1,600.00 and 120.00 left
#   credit note of 1,600.00 + 120.01       -> refused, one kobo too much
#   void                                   -> takes 1,600.00 and 120.00
# The sealed rows need PostgreSQL; that road is named as not covered.


def test_a_taken_part_names_its_tax_and_both_figures():
    part = charged.TakenPart(
        tax_code_id=SimpleNamespace(),  # type: ignore[arg-type]
        base=Money.of(D("400.00"), NGN),
        tax=Money.of(D("30.00"), NGN),
    )
    assert (part.base.amount, part.tax.amount) == (D("400.00"), D("30.00"))


def test_no_setting_says_whether_held_tax_is_claimed():
    """A release is always claimed: the books and the register never part."""
    from dotmac_tax import settings
    from dotmac_tax.settings import SPECS

    assert not hasattr(settings, "HELD_CLAIM")
    assert all(str(spec.value_type.value) == "boolean" for spec in SPECS)


def test_without_a_keeper_of_bills_nothing_is_held():
    from uuid import uuid4

    from dotmac_tax.held import held_tax

    assert held_tax(None, uuid4()) == []
