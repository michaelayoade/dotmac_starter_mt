"""A bank's reference names one movement of money: once for each bank account,
once in the company where the account is not known, over payments and advances."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_payables import references
from dotmac_payables.contracts import RefusedConflict
from dotmac_payables.records import SupplierAdvance
from dotmac_payables.service import _record_supplier_payment
from sqlalchemy.orm import Session

from tests.unit.test_payables_supplier_payments import (
    NOW,
    TENANT,
    _approve,
    _command,
    _create,
    _obligation,
    db,
)

__all__ = ["db"]  # the fixture, used by name

ONE, TWO = uuid4(), uuid4()
INSTRUMENT = "instrument:bank-main"  # as `_command` says it


def _paid(db: Session, reference: str, account: UUID | None, *, keyed: bool = True):
    n = uuid4().hex[:8]
    payment = _create(
        db, _command([(_obligation(db), "1000")], number=f"P-{n}"), key=f"c:{n}"
    )
    _approve(db, payment, key=f"a:{n}")
    key = (
        references.take(db, TENANT, reference, account, instrument=INSTRUMENT)
        if keyed
        else None
    )
    return _record_supplier_payment(
        db,
        scope=TenantScope(TENANT),
        payment_id=payment.id,
        bank_reference=reference,
        reference_key=key,
        recorded_by="user:recorder",
        idempotency_key=f"r:{n}",
        idempotency_expires_at=None,
        recorded_at=NOW,
    )


@pytest.mark.parametrize(
    ("first", "second", "used"),
    [
        (("FT 1", ONE), ("ft1", ONE), True),
        (("FT 1", ONE), ("FT 1", TWO), False),
        (("FT 1", ONE), ("FT 1", None), True),
        (("FT 1", None), ("F T1", ONE), True),
        (("FT 1", None), ("FT 1", None), True),
        (("FT 1", ONE), ("FT 11", ONE), False),
        (("FT|1", ONE), ("FT", None), False),
    ],
)
def test_once(db: Session, first, second, used: bool) -> None:
    kept = _paid(db, *first)
    if not used:
        assert references.take(db, TENANT, *second) != kept.reference_key
        return
    with pytest.raises(RefusedConflict, match=f"already used for {kept.number}"):
        references.take(db, TENANT, *second)


@pytest.mark.parametrize(
    ("account", "instrument", "used"),
    [(ONE, INSTRUMENT, True), (ONE, "another", False), (None, "another", True)],
)
def test_a_payment_from_before_is_compared_as_it_was(
    db: Session, account: UUID | None, instrument: str, used: bool
) -> None:
    _paid(db, "FT 1", None, keyed=False)
    if not used:
        references.take(db, TENANT, "FT 1", account, instrument=instrument)
        return
    with pytest.raises(RefusedConflict, match="already used"):
        references.take(db, TENANT, "FT 1", account, instrument=instrument)


def test_an_advance_uses_it_too(db: Session) -> None:
    db.add(
        SupplierAdvance(
            tenant_id=TENANT,
            number="ADV-1",
            supplier=uuid4(),
            paid_on=date(2026, 9, 2),
            currency_code="NGN",
            paid=Decimal("20000"),
            paid_from_account="bank",
            advance_account="advances",
            reference="FT 1",
            reference_key=references.take(db, TENANT, "FT 1", ONE),
        )
    )
    db.flush()
    with pytest.raises(RefusedConflict, match="already used for ADV-1"):
        references.take(db, TENANT, "ft 1", ONE)
