"""A part is missed only when late past the allowed days and not paid."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from dotmac_collections import ArrangementStandingV1
from dotmac_collections import agreeing as arrangements
from dotmac_kernel.cache import TenantScope


def _standing(remaining: str) -> ArrangementStandingV1:
    parts = (
        (datetime(2026, 6, 1, 12, tzinfo=UTC), Decimal(10)),
        (datetime(2026, 7, 1, 12, tzinfo=UTC), Decimal(10)),
    )
    return ArrangementStandingV1(
        arrangement_id=uuid4(),
        subject_ref="billing-account:x",
        lifecycle="accepted",
        accepted_at=parts[0][0],
        currency="NGN",
        remaining=Decimal(remaining),
        exposures=(),
        standing=frozenset(),
        recorded=frozenset(),
        parts=parts,
    )


def test_missed_only_past_the_allowed_days(monkeypatch) -> None:
    monkeypatch.setattr(arrangements, "resolve", lambda db, spec, **kw: 3)
    monkeypatch.setattr(arrangements, "company_day", lambda db, t, at: at.date())
    scope = TenantScope(uuid4())

    def missed(remaining: str, day: int) -> bool:
        at = datetime(2026, 6, day, 12, tzinfo=UTC)
        return arrangements._missed(None, scope, _standing(remaining), at)

    assert not missed("20", 4)  # still within the days
    assert missed("20", 5)
    assert not missed("10", 5)  # the late part is paid
