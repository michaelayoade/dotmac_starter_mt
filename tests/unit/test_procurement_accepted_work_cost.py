"""Accepted work counts until the bill comes, then the bill in its place. Not run."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_procurement import costs, ports

ORDER, LINE = uuid4(), uuid4()


def _totals(monkeypatch: pytest.MonkeyPatch, accepted: int, billed: int) -> list:
    rows = [("NGN", ORDER, LINE, Decimal(100), Decimal(accepted))] if accepted else []
    found = {LINE: (Decimal(billed), Decimal(billed * 130))} if billed else {}
    monkeypatch.setattr(ports, "billed", lambda *_: ports.Billed(found))
    db = SimpleNamespace(execute=lambda _q: SimpleNamespace(all=lambda: rows))
    ctx = SimpleNamespace(db=db, tenant_id=uuid4())
    return costs.AcceptedWork().totals(ctx, uuid4())  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "steps",
    [
        # accepted first, the bill after
        [(0, 0, []), (10, 0, [("NGN", Decimal("1000.00"))]), (10, 10, [])],
        # the bill first, accepted after
        [(0, 0, []), (0, 10, []), (10, 10, [])],
        # part billed: the rest stays
        [(10, 4, [("NGN", Decimal("600.00"))])],
    ],
)
def test_each_cost_once(monkeypatch: pytest.MonkeyPatch, steps: list) -> None:
    for accepted, billed, said in steps:
        assert _totals(monkeypatch, accepted, billed) == said
