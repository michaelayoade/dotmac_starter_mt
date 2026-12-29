"""What the modules' own definitions need, and which steps let somebody go."""

from __future__ import annotations

import pytest
from dotmac_customers import retention
from dotmac_kernel import still_missing
from dotmac_kernel.doctype import action, lets_go
from dotmac_procurement.models import PurchaseOrder, SupplierContract
from dotmac_work_orders import definitions as visits
from dotmac_work_orders.models import WorkOrder


def test_a_step_that_lets_somebody_go_is_even_off() -> None:
    step = action("leave", "Leave", right="zz.leave", from_states=("on",), to="off")
    assert step.even_off is None
    assert lets_go(step).even_off is True


@pytest.mark.parametrize(
    ("model", "asked"),
    [
        (retention.RetentionCase, {(("promised_on",), ("promise",))}),
        (SupplierContract, {(("value_currency",), ())}),
        (
            WorkOrder,
            {
                (("customer_id",), ("offer",)),
                (("installer_id",), ("approve_earning",)),
                (("earning_amount",), ("approve_earning",)),
            },
        ),
    ],
)
def test_a_module_declares_what_its_record_needs(
    model: type, asked: set[tuple[tuple[str, ...], tuple[str, ...]]]
) -> None:
    assert visits  # the visit's kind is laid on its table there
    declared = model.__kind__  # type: ignore[attr-defined]
    assert {(need.names, need.at) for need in declared.must} == asked


def test_an_order_waiting_for_approval_stays_listed_and_a_closed_one_does_not() -> None:
    declared = PurchaseOrder.__kind__  # type: ignore[attr-defined]
    assert still_missing._fillable(declared, ("supplier_id",), "pending_approval")
    assert not still_missing._fillable(declared, ("supplier_id",), "cancelled")
    assert not still_missing._fillable(declared, ("supplier_id",), "closed")
    # goods still come and the supplier's bill: receipts leave it, no step does
    assert still_missing._fillable(declared, ("supplier_id",), "partially_received")
