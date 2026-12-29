"""A payout is saved as said; other figures under one reference are refused."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payments import Payout, PayoutLine, payouts
from dotmac_payments.contracts import Conflict


def _payout(net: str) -> Payout:
    line = PayoutLine("ref-1", Decimal(100))
    return Payout("paystack", "po-1", "NGN", Decimal(net), date(2026, 6, 1), (line,))


def test_the_same_again_changes_nothing_and_other_figures_are_refused(
    monkeypatch,
) -> None:
    held = type("Row", (), {"id": "kept"})()
    db = type("Db", (), {"scalar": lambda self, q: held})()
    monkeypatch.setattr(
        payouts, "_saved", lambda db, row: payouts._as_said(_payout("98"))
    )
    scope = TenantScope(uuid4())
    assert (
        payouts.record_provider_payout(db, scope=scope, payout=_payout("98")) == "kept"
    )
    with pytest.raises(Conflict):
        payouts.record_provider_payout(db, scope=scope, payout=_payout("97"))


def test_a_payout_taken_back_is_not_held_for_booking(monkeypatch) -> None:
    """D-904: locked and read again."""
    gone = type("Row", (), {"withdrawn_at": date(2026, 6, 2)})()
    db = type("Db", (), {"scalar": lambda self, q: gone})()
    monkeypatch.setattr(
        payouts, "payout_of", stand_in(payouts.payout_of, lambda *a, **k: _payout("98"))
    )
    monkeypatch.setattr(
        payouts,
        "hold_provider_payouts",
        stand_in(payouts.hold_provider_payouts, lambda *a, **k: None),
    )
    with pytest.raises(Conflict):
        payouts.hold_payout(db, scope=TenantScope(uuid4()), payout_id=uuid4())


# To be written on a database (PostgreSQL), D-904: two people record 1,500
# given back on two payouts at once (one is refused it); one books while the
# other takes back (no booking stands for a withdrawn payout).
