"""A reference got outside, and one that expired."""

from __future__ import annotations

from dotmac_payments import references
from dotmac_payments.models import PaymentReference, ReferenceState


def test_expired_is_a_state_of_its_own() -> None:
    assert ReferenceState.EXPIRED.value == "expired"
    said = {
        str(check.sqltext)
        for check in PaymentReference.__table__.constraints
        if check.name == "ck_payment_references_status"
    }
    assert any("'expired'" in text for text in said)


def test_a_reference_got_outside_needs_nothing_sent() -> None:
    assert PaymentReference.__table__.c.delivery_id.nullable
    assert "expire" in references.__all__
