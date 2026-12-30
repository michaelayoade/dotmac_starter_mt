"""No closing statement without its bill (D-1795). Written new, not run.

Stand-ins: no database; the parts of the final bill and the waiting list are
given by each case.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_billing import papers
from dotmac_kernel.lists import SaidRefusal
from dotmac_money_flows import pay_back, waiting
from dotmac_subscriptions import final_bill


def _parts(monkeypatch, *waits: list[str]) -> None:
    parts = [
        SimpleNamespace(still_waiting=lambda ctx, account, w=words: w)
        for words in waits
    ]
    # a part that has nothing to ask
    parts.append(SimpleNamespace())
    monkeypatch.setattr(papers, "_final_parts", lambda: parts)


def test_nothing_waits_the_statement_goes(monkeypatch) -> None:
    _parts(monkeypatch, [])
    papers._no_bill_left_out(None, uuid.uuid4())


@pytest.mark.parametrize(
    "why",
    ["It may have been billed before the restore", "No VAT category is set"],
)
def test_any_waiting_reason_refuses(monkeypatch, why: str) -> None:
    _parts(monkeypatch, [f"Monthly: {why}"])
    # pressed twice: the same refusal
    for _ in range(2):
        with pytest.raises(SaidRefusal, match="still wait for their invoice"):
            papers._no_bill_left_out(None, uuid.uuid4())


def test_without_a_restore_the_list_button_bills_too(monkeypatch) -> None:
    billed = []
    part = SimpleNamespace(bill=lambda ctx, account: billed.append(account))
    monkeypatch.setattr(papers, "_final_parts", lambda: [part])
    monkeypatch.setattr(papers, "_closing_whole", lambda: None)
    db = SimpleNamespace(execute=lambda query: None)
    account = uuid.uuid4()
    papers._closing_list(SimpleNamespace(db=db, tenant_id=uuid.uuid4()), account, {})
    assert billed == [account]


def test_the_waiting_part_leaves_no_row_unsaid(monkeypatch) -> None:
    rows = [("Monthly", "No tax set", False), ("Install", "Paid, waiting", True)]
    monkeypatch.setattr(waiting, "of_account", lambda *a: rows)
    ctx = SimpleNamespace(db=None, tenant_id=uuid.uuid4())
    said = pay_back.FINAL_BILL.still_waiting(ctx, uuid.uuid4())
    assert len(said) == 2


@pytest.mark.parametrize("may", [True, False])
def test_the_preview_says_what_would_wait(monkeypatch, may: bool) -> None:
    charge = SimpleNamespace(
        starts_at=None,
        description="Install",
        price_includes_tax=True,
        price=SimpleNamespace(currency=SimpleNamespace(code="NGN"), amount=5000),
    )
    monkeypatch.setattr(final_bill, "final_charges", lambda *a, **k: [charge])
    monkeypatch.setattr(final_bill, "may_have_been_billed", lambda *a: may)
    ctx = SimpleNamespace(db=None, tenant_id=uuid.uuid4())
    ((_, amount),) = final_bill.FINAL_BILL.lines(ctx, uuid.uuid4())
    assert ("may have been billed" in amount) is may


def test_the_list_button_shows_amounts_and_no_address(monkeypatch) -> None:
    """D-1921: the same lines as the closing button, without who gets the
    statement."""
    asked: list[object] = []
    part = SimpleNamespace(lines=lambda ctx, account: [("Fibre, March", "NGN 5,000")])
    monkeypatch.setattr(papers, "_final_parts", lambda: [part])
    monkeypatch.setattr(papers, "_closing_whole", lambda: None)
    monkeypatch.setattr(
        papers, "_row", lambda *a: SimpleNamespace(id=1, currency="NGN", minor_units=2)
    )
    monkeypatch.setattr(papers.passing, "unused_on_parts", lambda *a: 0)
    monkeypatch.setattr(papers, "_goes_to", lambda *a: asked.append(a) or [])
    db = SimpleNamespace(execute=lambda query: SimpleNamespace(all=lambda: []))
    ctx = SimpleNamespace(db=db, tenant_id=uuid.uuid4())
    shown = papers.WORKS["closing.list"](ctx, uuid.uuid4())
    assert shown.rows[0] == ("Fibre, March", "NGN 5,000")
    assert asked == []
