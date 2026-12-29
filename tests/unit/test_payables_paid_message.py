"""D-633: "We paid" names what the bank sent and what was kept back. Written
new, not run. Stand-ins: the session, the setting and the notice."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import notices
from dotmac_payables.records import SupplierPaymentSheet


def test_the_message_says_what_was_sent_and_what_was_kept(monkeypatch) -> None:
    tenant, supplier = uuid4(), uuid4()
    sheet = SimpleNamespace(
        id=uuid4(),
        payment=str(uuid4()),
        number="SPAY-1",
        currency_code="NGN",
        value_date=date(2026, 1, 5),
        reference="TRF",
        supplier=supplier,
    )
    payment = SimpleNamespace(
        tenant_id=tenant,
        net_amount=Decimal("1025000"),
        wht_amount=Decimal("50000"),
    )
    db = SimpleNamespace(
        get=lambda model, _id: sheet if model is SupplierPaymentSheet else payment,
        execute=lambda _q: SimpleNamespace(
            all=lambda: [SimpleNamespace(supplier_number="INV-7")]
        ),
    )
    told: list = []
    monkeypatch.setattr(notices, "resolve", lambda *a, **k: True)
    monkeypatch.setattr(
        notices,
        "raise_notice",
        stand_in(notices.raise_notice, lambda *a, **k: told.append(k)),
    )
    ctx = SimpleNamespace(db=db, tenant_id=tenant)

    notices._tell(
        ctx, SupplierPaymentSheet, "pay", sheet.id, SimpleNamespace(value="k")
    )

    assert told[0]["values"]["amount"] == Decimal("1025000")
    assert told[0]["values"]["withheld"] == Decimal("50000")
