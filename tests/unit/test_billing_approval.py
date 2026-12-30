"""A typed invoice or credit note that needs approval."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import approval, invoice_page
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.stand_ins import stand_in


def _settings(monkeypatch: pytest.MonkeyPatch, on: bool, above: int) -> None:
    monkeypatch.setattr(
        approval,
        "resolve",
        lambda db, spec, tenant_id: on if spec.key.endswith("approval") else above,
    )


@pytest.mark.parametrize("what", [approval.INVOICE, approval.CREDIT])
@pytest.mark.parametrize(
    ("on", "above", "total", "needed"),
    [
        (False, 0, "1000000", False),
        (True, 0, "1", True),
        (True, 100, "100", False),
        (True, 100, "100.01", True),
    ],
)
def test_when_approval_is_needed(monkeypatch, what, on, above, total, needed) -> None:
    _settings(monkeypatch, on, above)
    monkeypatch.setattr(approval, "company_currency", lambda db, tenant_id: "NGN")
    assert approval.needed(None, uuid4(), what, Decimal(total), "NGN") is needed
    assert approval.needed(None, uuid4(), what, Decimal(total), "USD") is on


def test_changed_content_is_another_digest() -> None:
    account = uuid4()
    one = approval.content(account, "Router", Decimal(1), Decimal("10"))
    assert one == approval.content(account, "Router", Decimal(1), Decimal("10"))
    assert one != approval.content(account, "Router", Decimal(2), Decimal("10"))


def test_refused_where_approvals_do_not_run(monkeypatch) -> None:
    monkeypatch.setattr(approval, "active_contributions", lambda point: ())
    with pytest.raises(ActionRefused):
        approval.approvals()


@pytest.mark.parametrize(
    ("rights", "offered"),
    [
        (set(), []),
        ({"billing.invoice.void"}, ["void"]),
        ({"billing.invoice.credit", "billing.goodwill.give"}, ["credit", "goodwill"]),
    ],
)
def test_only_the_acts_one_may_do_are_asked_for(rights, offered) -> None:
    ctx = SimpleNamespace(can=lambda right: right in rights)
    assert [act for act, _ in invoice_page._asked_acts(ctx)] == offered
    assert invoice_page._may_ask(ctx) is bool(offered)


def test_another_reason_is_another_approval(monkeypatch) -> None:
    monkeypatch.setattr(
        approval,
        "taken_off",
        stand_in(approval.taken_off, lambda *args: (Decimal(0), 0)),
    )
    invoice = SimpleNamespace(id=uuid4(), minor_units=2)

    def said(why: str) -> str:
        return approval.act_content(None, uuid4(), "void", invoice, "10", why)

    assert said("wrong price") == said(" wrong price ")
    assert said("wrong price") != said("wrong customer")
