"""One quote that can't be expired stops no other (not run)."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_sales import jobs


def test_each_quote_is_expired_in_a_save_of_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found = [UUID(int=1), UUID(int=2), UUID(int=3)]
    saves: list[int] = []
    db = SimpleNamespace(scalars=lambda _q: SimpleNamespace(all=lambda: found))

    def transaction() -> object:
        saves.append(1)
        return nullcontext(db)

    def one(_db: object, _tenant: object, quote_id: UUID, _now: object) -> bool:
        if quote_id == found[1]:
            raise ValueError("something is missing")
        return True

    monkeypatch.setattr(jobs, "_expire", one)
    outcome = jobs.expire_quotes(
        SimpleNamespace(transaction=transaction),
        None,
        SimpleNamespace(tenant_id=UUID(int=9)),
    )
    assert outcome.counters == {"expired": 2}
    assert len(saves) == 4
