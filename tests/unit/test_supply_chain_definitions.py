"""Stock, purchasing and supplier bills: what each record may do, who may do it
and what the settings start at. Written from the definitions."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_inventory.models import StockDocument, Warehouse
from dotmac_kernel.models import Base, Party, Tenant
from dotmac_payables import approving, bank_link, match
from dotmac_payables.records import (
    SupplierAdvance,
    SupplierAdvanceUse,
    SupplierBill,
    SupplierCredit,
    SupplierCreditUse,
    SupplierPaymentSheet,
)
from dotmac_procurement import settings, supplier_rules
from dotmac_procurement.contracts import ContractError
from dotmac_procurement.models import (
    GoodsReceipt,
    PurchaseOrderChange,
    SupplierReturn,
    SupplierStop,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

# verb: (from, to)
_EXPECTED = [
    (
        SupplierCredit,
        "payables.supplier_credit",
        {
            "book": (("draft",), "booked"),
            "cancel": (("draft",), "cancelled"),
            "reverse": (("booked",), "reversed"),
        },
    ),
    (
        SupplierCreditUse,
        "payables.supplier_credit_use",
        {
            "apply": (("draft",), "applied"),
            "cancel": (("draft",), "cancelled"),
            "reverse": (("applied",), "reversed"),
        },
    ),
    (
        StockDocument,
        "inventory.stock_movement",
        {
            "book": (("draft",), "booked"),
            "cancel": (("draft",), "cancelled"),
            "reverse": (("booked",), "reversed"),
        },
    ),
    (
        GoodsReceipt,
        "procurement.goods_receipt",
        {
            "accept": (("draft",), "accepted"),
            "cancel": (("draft",), "cancelled"),
            "reverse": (("accepted",), "reversed"),
        },
    ),
    (
        SupplierReturn,
        "procurement.supplier_return",
        {
            "send": (("draft",), "sent"),
            "cancel": (("draft",), "cancelled"),
            "reverse": (("sent",), "reversed"),
        },
    ),
    (
        SupplierBill,
        "payables.supplier_bill",
        {
            "book": (("draft",), "booked"),
            "ask": (("draft",), "waiting"),
            "approve": (("waiting",), "booked"),
            "cancel": (("draft", "waiting"), "cancelled"),
            "reverse": (("booked",), "reversed"),
        },
    ),
    (
        SupplierPaymentSheet,
        "payables.supplier_payment",
        {
            "approve": (("draft",), "approved"),
            "pay": (("approved",), "paid"),
            "cancel": (("draft", "approved"), "cancelled"),
            "reverse": (("paid",), "reversed"),
        },
    ),
    (
        SupplierAdvance,
        "payables.supplier_advance",
        {
            "pay": (("draft",), "paid"),
            "cancel": (("draft",), "cancelled"),
            "reverse": (("paid",), "reversed"),
        },
    ),
]


@pytest.mark.parametrize(
    "model,prefix,expected", _EXPECTED, ids=[m.__name__ for m, _, _ in _EXPECTED]
)
def test_steps_of_each_record(model, prefix, expected) -> None:
    actions = {a.code: a for a in model.__kind__.lifecycle.actions}
    assert {c: (a.from_states, a.to) for c, a in actions.items()} == expected
    for code, item in actions.items():
        if code in ("ask",):  # asking is part of booking
            assert item.right == f"{prefix}.book"
        elif code == "approve" and prefix == "payables.supplier_bill":
            assert item.right == "payables.supplier_bill.approve_excess"
        else:
            assert item.right == f"{prefix}.{code}"


def test_a_change_order_is_refused_or_approved_only_while_waiting() -> None:
    actions = {a.code: a for a in PurchaseOrderChange.__kind__.lifecycle.actions}
    assert actions["submit"].to == "waiting"
    assert actions["approve"].from_states == ("waiting",)
    assert "waiting" in actions["refuse"].from_states
    assert actions["approve"].right != actions["submit"].right


def test_an_advance_is_applied_and_reversed_like_any_payment() -> None:
    assert "reverse" in {a.code for a in SupplierAdvanceUse.__kind__.lifecycle.actions}


def test_settings_start_where_nothing_extra_is_allowed() -> None:
    assert settings.OVER_RECEIPT_PERCENT.default == 0
    assert match.QUANTITY_TOLERANCE.default == 0
    assert match.PRICE_TOLERANCE.default == 0
    assert match.BILL_CEILING.default == "warn"
    assert Warehouse.__table__.c.allow_negative.default.arg is False


def test_a_second_person_is_never_compulsory_by_default() -> None:
    (only,) = approving.PROCESS.default_definition.otherwise
    assert [(who.kind.value, who.ref) for who in only.who] == [("role", "admin")]


def test_the_bank_file_asks_the_payment_right() -> None:
    assert bank_link.SUPPLIER_PAYMENTS.source_kind == "payables.supplier_payment"
    assert bank_link.SUPPLIER_PAYMENTS.right == "payables.supplier_payment.pay"


@pytest.mark.parametrize("active,refused", [(True, True), (False, False)])
def test_no_new_order_for_a_stopped_supplier(active: bool, refused: bool) -> None:
    engine = create_engine(
        "sqlite://",
        execution_options={
            "schema_translate_map": {"public": None, "mod_procurement": None}
        },
    )
    Base.metadata.create_all(
        engine, tables=[Tenant.__table__, Party.__table__, SupplierStop.__table__]
    )
    tenant, supplier = uuid4(), uuid4()
    with Session(engine) as db:
        db.add(
            SupplierStop(
                tenant_id=tenant, supplier=supplier, why="bad goods", active=active
            )
        )
        db.flush()
        order = SimpleNamespace(tenant_id=tenant, supplier_party_id=supplier)
        if refused:
            with pytest.raises(ContractError, match="bad goods"):
                supplier_rules.refuse_stopped(db, order)
        else:
            supplier_rules.refuse_stopped(db, order)
