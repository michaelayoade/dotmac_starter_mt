"""What was taken back before is named by the company's own day (group 30)."""

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_billing import money_back
from dotmac_kernel.cache import TenantScope


def test_an_entry_just_after_midnight_is_said_on_the_companys_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """23:30 world time on 31 January is 1 February in Lagos."""
    company = UUID(int=1)
    at = datetime(2027, 1, 31, 23, 30, tzinfo=UTC)
    asked = []

    def company_day(db, tenant_id, instant):
        asked.append((tenant_id, instant))
        return date(2027, 2, 1)

    monkeypatch.setattr(money_back, "company_day", company_day)
    entry = SimpleNamespace(
        amount=SimpleNamespace(
            currency=SimpleNamespace(code="NGN"), amount=Decimal("40000")
        ),
        occurred_at=at,
    )
    said = money_back.gone_back_words(None, TenantScope(company), (entry,))
    assert said == "NGN 40,000.00 on 1 February 2027"
    assert asked == [(company, at)]
