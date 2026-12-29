"""A return is sent only as it was approved, where the setting asks for that."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_procurement import returns
from dotmac_procurement.settings import RETURN_APPROVAL


@pytest.fixture
def _no_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(returns, "object_session", lambda row: None)
    monkeypatch.setattr(returns, "company_day", lambda db, tenant, at: at.date())


def test_off_at_the_start() -> None:
    assert RETURN_APPROVAL.default is False


@pytest.mark.usefixtures("_no_session")
def test_approval_holds_the_lines_it_saw(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant = uuid4()
    document = SimpleNamespace(
        id=uuid4(), tenant_id=tenant, approved_on=None, approved_digest=None
    )
    line = SimpleNamespace(
        supplier_return=document.id,
        receipt_line=uuid4(),
        returned=Decimal("1.0000"),
        serial_numbers=None,
    )
    locked = SimpleNamespace(all=lambda model: [line])
    db = SimpleNamespace(get=lambda model, key: document, scalars=lambda query: [line])
    monkeypatch.setattr(returns, "resolve", lambda *a, **k: True)

    assert returns._not_approved(db, tenant, document.id) == "Approve it first."
    returns._approve(locked, document, None, datetime.now(UTC))
    assert returns._not_approved(db, tenant, document.id) is None
    line.returned = Decimal("2")
    assert returns._not_approved(db, tenant, document.id) == "Approve it first."
