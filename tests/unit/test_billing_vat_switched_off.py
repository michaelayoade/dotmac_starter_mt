"""A company that charges no VAT: what its lines say, and the switch when Tax
comes. Made-up data. Written, not run."""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import invoice_draft_issue, invoice_health
from dotmac_kernel import module_choice
from dotmac_kernel.testing.stand_ins import stand_in


@pytest.mark.parametrize(("vat", "said"), [(True, " with VAT"), (False, "")])
def test_a_price_is_said_to_hold_vat_only_where_vat_is_charged(vat, said) -> None:
    line = SimpleNamespace(
        quantity=Decimal(1),
        price=Decimal("300.00"),
        price_includes_tax=True,
        description="Fibre",
    )
    words = invoice_draft_issue._words(line, Decimal(0), 2, vat)
    assert words == f"Fibre (1 x 300.00{said})"


@pytest.mark.parametrize(
    ("codes", "stored", "written"),
    [
        ({"tax"}, False, [True]),
        ({"tax"}, True, []),
        ({"banking"}, False, []),
    ],
)
def test_switching_tax_on_switches_charging_vat_on(
    monkeypatch, codes, stored, written
) -> None:
    saved: list[object] = []
    monkeypatch.setattr(
        invoice_health,
        "resolve",
        stand_in(invoice_health.resolve, lambda *a, **k: stored),
    )
    monkeypatch.setattr(
        invoice_health,
        "upsert_by_key",
        stand_in(invoice_health.upsert_by_key, lambda *a, **k: saved.append(a[3])),
    )
    invoice_health._charges_vat_again(
        None, uuid4(), frozenset(codes), datetime.now(UTC), "admin"
    )
    assert saved == written
    assert invoice_health._charges_vat_again in module_choice._switching_on
