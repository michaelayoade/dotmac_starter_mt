"""What is open on an invoice, with credit and invoices brought over at opening."""

from __future__ import annotations

import sqlite3

import pytest
from dotmac_billing.open_amount import open_amount

TABLES = {
    "documents": "id, tenant_id, grand_total, credits_document_id, lifecycle",
    "allocation_effects": "tenant_id, document_id, amount_delta, created_at",
    "non_cash_credit_effects": (
        "tenant_id, document_id, availability_delta, created_at"
    ),
    "opening_cash_effects": "tenant_id, document_id, amount_delta, created_at",
    "withholding_discharges": "tenant_id, document_id, amount_delta, created_at",
    "opening_receivable_bases": (
        "tenant_id, document_id, initial_receivable, receipt_id"
    ),
    "opening_import_receipts": "tenant_id, original_receipt_id, created_at",
    "document_events": "tenant_id, document_id, event_kind, occurred_at",
}


def _open(rows: dict[str, list[tuple[object, ...]]]) -> float:
    db = sqlite3.connect(":memory:")
    db.execute("ATTACH ':memory:' AS mod_billing")
    for name, columns in TABLES.items():
        db.execute(f"CREATE TABLE mod_billing.{name} ({columns})")  # noqa: S608
    db.execute(
        "INSERT INTO mod_billing.documents VALUES ('i', 't', 10000, NULL, 'issued')"
    )
    for name, values in rows.items():
        for row in values:
            marks = ", ".join("?" * len(row))
            db.execute(f"INSERT INTO mod_billing.{name} VALUES ({marks})", row)  # noqa: S608
    (found,) = db.execute(
        f"SELECT {open_amount()} FROM mod_billing.documents d WHERE d.id = 'i'"  # noqa: S608
    ).fetchone()
    db.close()
    return found


PAID = ("t", "i", 6000, "2026-07-01")
OPENING_CREDIT = ("t", "i", -4000, "2026-07-01")
BROUGHT_OVER = ("t", "i", 2500, "r")


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ({}, 10000),
        ({"allocation_effects": [PAID]}, 4000),
        ({"allocation_effects": [PAID], "opening_cash_effects": [OPENING_CREDIT]}, 0),
        (
            {
                "opening_cash_effects": [
                    OPENING_CREDIT,
                    ("t", "i", 4000, "2026-07-02"),
                ]
            },
            10000,
        ),
        ({"opening_receivable_bases": [BROUGHT_OVER]}, 2500),
        ({"document_events": [("t", "i", "voided", "2026-07-02")]}, 0),
        ({"documents": [("c", "t", 3000, "i", "issued")]}, 7000),
        (
            {
                "documents": [("c", "t", 3000, "i", "issued")],
                "document_events": [("t", "c", "voided", "2026-07-02")],
            },
            10000,
        ),
        (
            {
                "opening_receivable_bases": [BROUGHT_OVER],
                "opening_import_receipts": [("t", "r", "2026-07-02")],
            },
            0,
        ),
    ],
)
def test_open_on_an_invoice(rows, expected) -> None:
    assert _open(rows) == expected
