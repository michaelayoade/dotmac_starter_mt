"""D-581: withheld tax counts in a return while the payment is paid. Written
new, not run. Stand-ins: tax's three calls; a real register is not exercised.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import tax_link, withholding

_DAY = date(2026, 1, 5)
_NOW = datetime(2026, 1, 2, tzinfo=UTC)


def test_worked_out_at_approval_and_not_counted_until_paid(monkeypatch) -> None:
    did: list = []
    monkeypatch.setattr(
        withholding,
        "resolve",
        lambda db, spec, **_: "a",
    )
    real = tax_link._Tax()
    tax = SimpleNamespace(
        withhold=stand_in(
            real.withhold, lambda db, **_: Money.of("50000", currency("NGN"))
        ),
        take_back=stand_in(real.take_back, lambda db, **how: did.append(how)),
        count_again=stand_in(real.count_again, lambda db, **how: did.append(how)),
    )
    monkeypatch.setattr(withholding, "supplier_tax", lambda: tax)
    tenant = uuid4()
    lines = withholding.withholdings_for(
        None,
        tenant_id=tenant,
        authority=uuid4(),
        payment_number="P-1",
        supplier_ref="s",
        base=Decimal("1000000"),
        currency_code="NGN",
        day=_DAY,
        now=_NOW,
    )
    said = {"tenant_id": tenant, "payment_number": "P-1", "day": _DAY, "now": _NOW}
    withholding.counts_when_paid(None, **said)
    withholding.counts_when_paid(None, once_ref="refund:R-1", **said)
    withholding.counts_no_more(None, why="reversed", **said)

    assert [x.amount for x in lines] == [Decimal("50000")]
    assert [x["once_ref"] for x in did] == [
        "unpaid",
        "unpaid",
        "refund:R-1",
        "reversed",
    ]
    # only what was never paid may count before the planned day
    assert [x["was_unpaid"] for x in did if "was_unpaid" in x] == [True, False]
    assert {x["source_ref"] for x in did} == {"payables.supplier_payment:P-1"}


def test_a_base_of_nothing_is_asked_and_leaves_its_evidence(monkeypatch) -> None:
    """Skipped before: nothing said that tax had been thought of at all."""
    asked: list[Decimal] = []
    monkeypatch.setattr(withholding, "resolve", lambda db, spec, **_: "a")
    real = tax_link._Tax()

    def none_due(db, *, paid, **_):
        asked.append(paid.base.amount)
        return Money.of("0", currency("NGN"))

    tax = SimpleNamespace(
        withhold=stand_in(real.withhold, none_due),
        take_back=stand_in(real.take_back, lambda db, **_: None),
    )
    monkeypatch.setattr(withholding, "supplier_tax", lambda: tax)
    lines = withholding.withholdings_for(
        None,
        tenant_id=uuid4(),
        authority=uuid4(),
        payment_number="P-2",
        supplier_ref="s",
        base=Decimal(0),
        currency_code="NGN",
        day=_DAY,
        now=_NOW,
    )
    assert (asked, lines) == ([Decimal(0)], ())
