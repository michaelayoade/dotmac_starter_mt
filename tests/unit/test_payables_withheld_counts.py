"""D-581: withheld tax counts in a return while the payment is paid. Written
new, not run. Stand-ins: tax's three calls; a real register is not exercised.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import withholding

_DAY = date(2026, 1, 5)
_NOW = datetime(2026, 1, 2, tzinfo=UTC)


def test_worked_out_at_approval_and_not_counted_until_paid(monkeypatch) -> None:
    did: list = []
    monkeypatch.setattr(
        withholding,
        "resolve",
        lambda db, spec, **_: str(uuid4()) if spec is withholding.JURISDICTION else "a",
    )
    monkeypatch.setattr(
        withholding,
        "determine_tax_set",
        stand_in(
            withholding.determine_tax_set,
            lambda db, **_: SimpleNamespace(
                tax_amount=SimpleNamespace(amount=Decimal("50000"))
            ),
        ),
    )
    monkeypatch.setattr(
        withholding,
        "take_back_charged",
        stand_in(withholding.take_back_charged, lambda db, **how: did.append(how)),
    )
    monkeypatch.setattr(
        withholding,
        "count_charged_again",
        stand_in(withholding.count_charged_again, lambda db, **how: did.append(how)),
    )
    tenant = uuid4()
    lines = withholding.withholdings_for(
        None,
        tenant_id=tenant,
        payment_number="P-1",
        supplier_ref="s",
        base=Decimal("1000000"),
        currency_code="NGN",
        day=_DAY,
        now=_NOW,
    )
    said = {"tenant_id": tenant, "payment_number": "P-1", "day": _DAY, "now": _NOW}
    withholding.counts_when_paid(None, **said)
    withholding.counts_no_more(None, why="reversed", **said)

    assert [x.amount for x in lines] == [Decimal("50000")]
    assert [x["once_ref"] for x in did] == ["unpaid", "unpaid", "reversed"]
    assert {x["source_ref"] for x in did} == {"payables.supplier_payment:P-1"}
