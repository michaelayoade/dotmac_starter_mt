"""The bank confirms a line: its source locks first, then Banking, as a bounce
takes them. Written new, not run.
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_banking import bankfile

from app.example.pay_back_ports import module


class _Stop(Exception):
    pass


def test_the_source_locks_before_banking_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[tuple[str, object]] = []
    tenant, item = uuid4(), uuid4()
    line = SimpleNamespace(
        tenant_id=tenant,
        source_kind="k",
        source_id=item,
        file_id=uuid4(),
        status="waiting",
    )
    source = SimpleNamespace(
        lock_first=lambda db, t, ids: order.append(("source", list(ids)))
    )
    rows = {
        bankfile.BankFileLine: line,
        bankfile.BankFile: SimpleNamespace(account_id=uuid4()),
        bankfile.BankAccount: SimpleNamespace(),
    }
    db = SimpleNamespace(get=lambda model, key: rows[model], refresh=lambda row: None)
    ctx = SimpleNamespace(db=db, tenant_id=tenant)

    def stop(*args: object) -> None:
        raise _Stop

    monkeypatch.setattr(bankfile, "_source", lambda kind: source)
    monkeypatch.setattr(bankfile, "_ask_right", lambda *a: None)
    monkeypatch.setattr(bankfile, "_day_may_be", stop)
    monkeypatch.setattr(
        bankfile, "_one_at_a_time", lambda db, t, kind, i: order.append(("banking", i))
    )
    with pytest.raises(_Stop):
        bankfile.mark_line_paid(
            ctx, uuid4(), day=date(2026, 6, 1), reference="R", key=None
        )  # type: ignore[arg-type]
    assert order == [("source", [item]), ("banking", item)]


def test_the_pay_back_source_says_what_it_locks_first() -> None:
    (contribution,) = module.contributions
    assert contribution.entry.lock_first.__name__ == "lock_before_the_bank"
