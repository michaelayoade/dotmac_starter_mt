"""The table takes any well-formed purpose word and never lets one change."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

_INSERT = text("""
    INSERT INTO mod_payments.payment_intents
        (id, tenant_id, reference, payer_reference, target_reference, purpose,
         provider_type, channel, currency_code, minor_units, requested_amount,
         status, opened_at)
    VALUES (:id, :tenant, :reference, 'payer:1', 'target:1', :purpose,
            'BANK', 'TRANSFER', 'NGN', 2, 1, 'PENDING', now())
""")


def _insert(db, tenant, purpose: str) -> uuid.UUID:
    row = uuid.uuid4()
    db.execute(
        _INSERT,
        {"id": row, "tenant": tenant.id, "reference": row.hex, "purpose": purpose},
    )
    return row


@pytest.mark.parametrize(
    "purpose",
    [
        "INVOICE_SETTLEMENT",
        "ACCOUNT_CREDIT_DEPOSIT",
        "SERVICE_FEE",
        "PURCHASE_FUNDING",
        "A_NEW_PURPOSE",
    ],
)
def test_a_well_formed_word_is_taken(admin_session, tenant_a, purpose) -> None:
    _insert(admin_session, tenant_a, purpose)


@pytest.mark.parametrize("purpose", ["lower_case", "AB", "1ABC", "HAS SPACE"])
def test_a_word_of_another_form_is_refused(admin_session, tenant_a, purpose) -> None:
    with pytest.raises(IntegrityError):
        _insert(admin_session, tenant_a, purpose)


def test_a_purpose_never_changes(admin_session, tenant_a) -> None:
    row = _insert(admin_session, tenant_a, "SERVICE_FEE")
    with pytest.raises(IntegrityError, match="never changes"):
        admin_session.execute(
            text(
                "UPDATE mod_payments.payment_intents "
                "SET purpose = 'INVOICE_SETTLEMENT' WHERE id = :id"
            ),
            {"id": row},
        )
