"""Staff add files on bills, orders, receipts and returns; nobody outside does."""

from __future__ import annotations

import pytest
from dotmac_payables.records import SupplierBill
from dotmac_procurement.models import GoodsReceipt, PurchaseOrder, SupplierReturn


@pytest.mark.parametrize(
    "model", [SupplierBill, PurchaseOrder, GoodsReceipt, SupplierReturn]
)
def test_staff_files_are_taken_until_cancelled(model) -> None:
    kind = model.__kind__

    assert kind.files is not None
    assert "cancelled" not in kind.files
    assert not any(said.attaches for said in kind.shown)
