"""A chosen quote above the request's estimate. Not run."""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

from dotmac_procurement import vendor_work


def _asked(monkeypatch, quoted, estimate, *, unpriced=False, percent=0):
    monkeypatch.setattr(vendor_work, "resolve", lambda *a, **k: percent)
    db = SimpleNamespace(
        get=lambda model, key: SimpleNamespace(
            id=key, total_estimated_amount=Decimal(estimate)
        ),
        scalar=lambda query: uuid.uuid4() if unpriced else None,
    )
    request = SimpleNamespace(
        tenant_id=uuid.uuid4(), source_requisition_id=uuid.uuid4()
    )
    bid = SimpleNamespace(total_amount=Decimal(quoted), currency_code="NGN")
    return vendor_work._asked_as(db, request, bid)


def test_within_the_estimate_is_the_ordinary_choice(monkeypatch) -> None:
    assert _asked(monkeypatch, 100, 100) == ("award", "")


def test_above_it_says_both_amounts(monkeypatch) -> None:
    subject, note = _asked(monkeypatch, 101, 100)

    assert subject == "award_above_estimate"
    assert note == "quote 101.00 NGN, estimate 100.00"


def test_the_margin_is_a_setting(monkeypatch) -> None:
    assert _asked(monkeypatch, 105, 100, percent=5)[0] == "award"


def test_without_an_estimate_it_says_so(monkeypatch) -> None:
    subject, note = _asked(monkeypatch, 1, 100, unpriced=True)

    assert subject == "award_above_estimate"
    assert note.endswith("no estimate")
