"""Evidence on a tax duty: on a filing period, a payment and a return."""

from __future__ import annotations

from dotmac_tax.models import TaxFilingObligation, TaxPayment, TaxReturn


def test_duties_take_files() -> None:
    assert TaxFilingObligation.__kind__.files == ()
    assert TaxPayment.__kind__.files == ()
    assert "filed" in TaxReturn.__kind__.files
    assert "superseded" not in TaxReturn.__kind__.files
