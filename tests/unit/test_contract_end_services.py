"""Ending the services under a contract in notice (not run)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_commercial_agreements import contracts


@pytest.mark.parametrize("why", ["", "It has ended."])
def test_what_is_not_set_is_refused_with_its_reason(
    monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    tenant, sub = uuid4(), uuid4()
    line = SimpleNamespace(
        tenant_id=tenant, removed_on=None, contract_id=uuid4(), subscription_id=sub
    )
    contract = SimpleNamespace(
        status="notice", last_day=date(2027, 1, 31), number="CT-1"
    )
    asked = []

    def end(ctx: object, ids: list, day: date, **_: object) -> dict:
        asked.append((ids, day))
        return {sub: why} if why else {}

    monkeypatch.setattr(contracts, "_contract", lambda *a: contract)
    monkeypatch.setattr(contracts, "END_SERVICES", [end])
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda *a: line),
        tenant_id=tenant,
        now=datetime.now(UTC),
    )
    if why:
        with pytest.raises(contracts.ActionRefused) as refused:
            contracts._end_with_contract(ctx, uuid4(), {})
        assert why in refused.value.word.default
    else:
        contracts._end_with_contract(ctx, uuid4(), {})
    assert asked == [([sub], date(2027, 1, 31))]
