"""What a switched-off module would have said is not read as "nothing there"."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import money_back, papers
from dotmac_billing.errors import BillingRuleViolation
from dotmac_kernel.lists import ActionRefused
from dotmac_payables import capitalise, match
from dotmac_payables.contracts import InvalidTransition


def test_a_reversal_keeps_no_asset_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(capitalise, "maker", lambda: None)
    line = SimpleNamespace(asset_category_id=uuid4(), asset_pieces=None)
    with pytest.raises(InvalidTransition):
        capitalise.on_reversal(None, [line], reason="wrong", day=None)
    plain = SimpleNamespace(asset_category_id=None, asset_pieces=None)
    capitalise.on_reversal(None, [plain], reason="wrong", day=None)


def test_a_refund_waits_for_whoever_knows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(money_back, "missing_parts", lambda point: ("money flows",))
    with pytest.raises(BillingRuleViolation):
        money_back._in_use_from(None, uuid4(), SimpleNamespace(source_system="x"))


def test_no_closing_bill_without_a_part(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(papers, "missing_parts", lambda point: ("subscriptions",))
    with pytest.raises(ActionRefused):
        papers._closing_whole()


def test_a_charge_typed_here_asks_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(money_back, "missing_parts", lambda point: ("money flows",))
    typed = SimpleNamespace(source_system="billing")
    assert money_back._in_use_from(None, uuid4(), typed) is None


def test_only_a_line_buying_calls_no_asset_is_booked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cable, router, unsaid = uuid4(), uuid4(), uuid4()
    facts = {
        cable: SimpleNamespace(makes_assets=False),
        router: SimpleNamespace(makes_assets=True),
        unsaid: SimpleNamespace(makes_assets=None),
    }
    monkeypatch.setattr(
        match, "_orders", lambda db, tenant, ids: {i: facts[i] for i in ids}
    )
    assert not match.may_make_assets(None, uuid4(), [cable])
    assert match.may_make_assets(None, uuid4(), [cable, router])
    assert match.may_make_assets(None, uuid4(), [unsaid])
