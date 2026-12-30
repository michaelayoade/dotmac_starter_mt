"""An older period still to be billed again is named before a service is closed
(D-1937). Written new, not run.

Stand-ins: no database."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from dotmac_subscriptions import pages
from dotmac_subscriptions.charged import charges


class _Db:
    def __init__(self, keys) -> None:
        self.keys = keys

    def scalars(self, query):
        return SimpleNamespace(all=lambda: self.keys)


def test_a_line_to_be_billed_again_is_left_out_and_refuses() -> None:
    older = uuid4()
    report = charges.AccountReport()
    charges._still_to_bill_again(_Db([older]), uuid4(), uuid4(), report)
    assert report.waiting == [older] and report.unbilled == [older]


def test_a_line_already_named_as_waiting_is_not_named_twice() -> None:
    line = uuid4()
    report = charges.AccountReport(waiting=[line])
    charges._still_to_bill_again(_Db([line]), uuid4(), uuid4(), report)
    assert report.waiting == [line] and report.unbilled == [line]
    charges._still_to_bill_again(_Db([line]), uuid4(), uuid4(), report)
    assert report.waiting == [line] and report.unbilled == [line]


def test_nothing_voided_changes_nothing() -> None:
    report = charges.AccountReport()
    charges._still_to_bill_again(_Db([]), uuid4(), uuid4(), report)
    assert report == charges.AccountReport()


def test_it_says_which_lines_wait_for_this_alone() -> None:
    older, waiting = uuid4(), uuid4()
    report = charges.AccountReport(waiting=[waiting])
    added = charges._still_to_bill_again(
        _Db([older, waiting]), uuid4(), uuid4(), report
    )
    assert added == [older]


def test_nothing_more_shows_each_period_to_be_billed_again(monkeypatch) -> None:
    """With its dates and amount, before the press."""
    tenant = uuid4()
    contract = SimpleNamespace(id=uuid4(), tenant_id=tenant, billing_account_id=uuid4())
    row = SimpleNamespace(
        starts_at=datetime(2026, 3, 1, tzinfo=UTC),
        ends_at=datetime(2026, 4, 1, tzinfo=UTC),
    )
    charge = SimpleNamespace(
        key="march",
        description="Line",
        starts_at=None,
        ends_at=None,
        price=SimpleNamespace(
            currency=SimpleNamespace(code="NGN"), amount=Decimal("100")
        ),
    )
    asked: dict = {}
    monkeypatch.setattr(pages, "final_charges", lambda *a, **k: asked.update(k) or [])
    monkeypatch.setattr(pages, "read_charge", lambda *a: charge)
    monkeypatch.setattr(pages, "_row_key", lambda row: "march")
    monkeypatch.setattr(pages, "company_day", lambda db, tenant, at: at.date())
    db = SimpleNamespace(
        get=lambda *a: contract, scalars=lambda q: _Db([row]).scalars(q)
    )
    ctx = SimpleNamespace(db=db, tenant_id=tenant)
    worked = pages._nothing_more_works(ctx, str(contract.id), {})
    assert asked["named_apart"] is True
    assert worked.rows == (("Line, 2026-03-01 to 2026-04-01", "NGN 100.00"),)


def test_a_period_whose_amount_cannot_be_read_is_still_shown(monkeypatch) -> None:
    tenant = uuid4()
    contract = SimpleNamespace(id=uuid4(), tenant_id=tenant, billing_account_id=uuid4())
    row = SimpleNamespace(
        starts_at=datetime(2026, 3, 1, tzinfo=UTC),
        ends_at=datetime(2026, 4, 1, tzinfo=UTC),
    )
    monkeypatch.setattr(pages, "final_charges", lambda *a, **k: [])
    monkeypatch.setattr(pages, "read_charge", lambda *a: None)
    monkeypatch.setattr(pages, "_row_key", lambda row: "march")
    monkeypatch.setattr(pages, "company_day", lambda db, tenant, at: at.date())
    db = SimpleNamespace(
        get=lambda *a: contract, scalars=lambda q: _Db([row]).scalars(q)
    )
    ctx = SimpleNamespace(db=db, tenant_id=tenant)
    worked = pages._nothing_more_works(ctx, str(contract.id), {})
    assert worked.rows == (
        (
            "A period to be billed again, 2026-03-01 to 2026-04-01",
            "no amount can be read",
        ),
    )
