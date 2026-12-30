"""The customer's sign-off on a visit, and an allowance that was ended."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import DomainError
from dotmac_usage_rating import buying, month_use
from dotmac_work_orders import field

NOW = datetime(2026, 4, 10, tzinfo=UTC)


@pytest.fixture
def _no_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(buying, "object_session", lambda row: None)
    monkeypatch.setattr(buying, "company_day", lambda db, tenant, at: at.date())


def _visit() -> SimpleNamespace:
    return SimpleNamespace(
        signoff=None,
        signed_name=None,
        signed_at=None,
        signoff_reason=None,
        signoff_by=None,
    )


def _act(**values: object) -> SimpleNamespace:
    return SimpleNamespace(values=values, reason="not happy")


def test_a_signature_needs_a_name_and_a_yes() -> None:
    row = _visit()
    for values in ({"signer": "A"}, {"agrees": True}):
        with pytest.raises(DomainError):
            field.sign_off(row, _act(**values), NOW)
    field.sign_off(row, _act(signer="Test Person", agrees=True), NOW)
    assert (row.signoff, row.signed_name) == ("signed", "Test Person")
    with pytest.raises(DomainError):
        field.refused_to_sign(row, _act(), NOW)


def test_a_refusal_keeps_why_and_may_be_followed_by_a_signature() -> None:
    row = _visit()
    field.refused_to_sign(row, _act(), NOW)
    assert (row.signoff, row.signoff_reason) == ("refused", "not happy")
    field.sign_off(row, _act(signer="Test Person", agrees=True), NOW)
    assert row.signoff_reason is None


def test_the_customer_answer_stands_over_a_typed_one() -> None:
    row = _visit()
    field.sign_off(row, _act(signer="Test Person", agrees=True), NOW)
    assert row.signoff_by == "typed_in"
    field.customer_answers(row, _act(), NOW, False)
    assert (row.signoff, row.signoff_by) == ("refused", "customer_portal")
    with pytest.raises(DomainError):
        field.sign_off(row, _act(signer="Test Person", agrees=True), NOW)
    field.customer_answers(row, _act(), NOW, True)
    assert (row.signoff, row.signed_name) == ("signed", None)
    with pytest.raises(DomainError):
        field.customer_answers(row, _act(), NOW, False)


@pytest.mark.usefixtures("_no_session")
def test_an_ended_allowance_stands_for_this_month_and_not_the_next() -> None:
    row = SimpleNamespace(
        tenant_id=uuid4(), service_id=uuid4(), ends_from=None, origin=None, reason=""
    )
    buying._end(None, row, SimpleNamespace(reason="left the plan"), NOW)
    assert row.ends_from == date(2026, 5, 1)
    db = SimpleNamespace(scalars=lambda statement: [row])
    assert month_use.current_allowances(db, uuid4(), date(2026, 4, 30)) == [row]
    assert month_use.current_allowances(db, uuid4(), date(2026, 5, 1)) == []
