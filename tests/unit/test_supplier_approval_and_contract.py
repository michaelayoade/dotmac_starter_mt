"""Approvals, proofs and contracts, from their definitions and rules."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_procurement import (
    changes,
    commitments,
    supplier_reminders,
    supplier_rules,
    suppliers,
)
from dotmac_procurement.contracts import ContractError
from dotmac_procurement.models import (
    SupplierApproval,
    SupplierContract,
    SupplierContractStatus,
)
from dotmac_procurement.settings import (
    CONTRACT_VALUE_RULE,
    ENDED_PROOF_ENDS,
    ORDER_NEEDS_APPROVAL,
)

TODAY = date(2027, 3, 1)


def _actions(model: type) -> dict[str, tuple[tuple[str, ...], str, str]]:
    return {
        a.code: (tuple(a.from_states), a.to, a.right)
        for a in model.__kind__.lifecycle.actions
    }


def test_only_who_approves_decides_about_an_approval() -> None:
    said = _actions(SupplierApproval)

    for code in ("approve", "refuse", "withdraw"):
        assert said[code][2] == "procurement.supplier_approval.approve"
    assert said["approve"][:2] == (("asked",), "approved")


def test_a_contract_runs_from_draft_and_no_step_says_run_out() -> None:
    said = _actions(SupplierContract)

    assert said["activate"][:2] == (("draft",), "active")
    assert {to for _, to, _ in said.values()} == {"active", "completed", "ended"}


def test_the_ordering_rule_is_off_at_the_start() -> None:
    assert ORDER_NEEDS_APPROVAL.default == "off"


def test_the_latest_proof_of_a_kind_counts() -> None:
    old = SimpleNamespace(proof="Tax clearance", valid_until=date(2026, 12, 31))
    new = SimpleNamespace(proof="Tax clearance", valid_until=date(2027, 12, 31))
    other = SimpleNamespace(proof="Pension", valid_until=date(2027, 1, 31))

    assert supplier_rules.ended_proofs([old, new, other], TODAY) == [other]


def test_an_order_names_only_a_running_contract_of_its_supplier() -> None:
    supplier = uuid.uuid4()
    order = SimpleNamespace(supplier_party_id=supplier)
    contract = SimpleNamespace(
        supplier=supplier,
        status=SupplierContractStatus.ACTIVE,
        starts_on=date(2027, 1, 1),
        ends_on=TODAY,
    )

    assert supplier_rules.contract_refusal(contract, order, TODAY) is None
    for change in (
        {"supplier": uuid.uuid4()},
        {"status": SupplierContractStatus.DRAFT},
        {"ends_on": date(2027, 2, 28)},
        {"starts_on": date(2027, 3, 2)},
    ):
        wrong = SimpleNamespace(**{**vars(contract), **change})
        assert supplier_rules.contract_refusal(wrong, order, TODAY)


def test_ordered_is_shown_against_the_value_and_other_money_is_named() -> None:
    said = suppliers.ordered_said(
        Decimal(100), "USD", {"USD": Decimal(120), "EUR": Decimal(5)}
    )

    assert said == "120.00 USD of 100.00, over the value; also 5.00 EUR"


def test_a_reminder_is_due_before_and_once_after_the_end() -> None:
    mark = supplier_reminders.mark_for

    assert mark(date(2027, 3, 31), TODAY, 30) == "soon"
    assert mark(date(2027, 4, 1), TODAY, 30) is None
    assert mark(date(2027, 2, 28), TODAY, 30) == "ended"
    assert mark(date(2027, 3, 31), TODAY, 0) is None


def test_an_approval_for_categories_takes_only_their_items() -> None:
    cables, above, other = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    assert supplier_rules.covered([frozenset({above})], (cables, above))
    assert not supplier_rules.covered([frozenset({other})], (cables, above))
    assert not supplier_rules.covered([frozenset({other})], ())
    assert supplier_rules.covered([frozenset()], ())


def test_a_contract_value_warns_at_the_start() -> None:
    assert CONTRACT_VALUE_RULE.default == "warn"
    assert supplier_rules.over_value(Decimal(100), Decimal(80), Decimal(21))
    assert not supplier_rules.over_value(Decimal(100), Decimal(80), Decimal(20))
    assert not supplier_rules.over_value(None, Decimal(80), Decimal(999))
    assert "over" not in suppliers.ordered_said(
        Decimal(1), "USD", {"USD": Decimal(2)}, warns=False
    )


def test_an_ended_proof_ends_the_approval_at_the_start() -> None:
    assert ENDED_PROOF_ENDS.default is True


def test_nobody_approves_the_vendor_they_belong_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(suppliers, "object_session", lambda row: object())
    monkeypatch.setattr(suppliers, "own_vendor", lambda *_: "your own")
    row = SimpleNamespace(
        tenant_id=uuid.uuid4(), supplier=uuid.uuid4(), created_at=None, valid_to=TODAY
    )

    locked = SimpleNamespace(actor_id="x")
    assert suppliers._may_approve(locked, row) == "your own"


def test_under_refuse_an_order_names_its_supplier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(supplier_rules, "refuse_stopped", lambda *_: None)
    monkeypatch.setattr(supplier_rules, "resolve", lambda *_a, **_k: "refuse")
    order = SimpleNamespace(tenant_id=uuid.uuid4(), supplier_party_id=None)

    with pytest.raises(ContractError, match="choose the supplier"):
        supplier_rules.check_order(None, order)


@pytest.mark.parametrize("module", [commitments, changes])
def test_approving_and_raising_ask_again(module: object) -> None:
    assert module.check_order is supplier_rules.check_order


def test_a_contract_without_a_value_needs_no_currency() -> None:
    assert suppliers.ordered_said(None, None, {}) == ""
    assert suppliers.ordered_said(None, None, {"USD": Decimal(5)}) == "5.00 USD"


def test_the_guard_on_sent_orders_covers_the_contract() -> None:
    made = (
        Path(supplier_rules.__file__).parent
        / "migrations/versions/pc_0012_supplier_contracts.py"
    ).read_text()

    assert "NEW.contract_id IS DISTINCT FROM OLD.contract_id" in made
    assert "'dotmac.purchase_order_change', true) = NEW.id::text" in made
    assert "_guard_orders(True)" in made and "_guard_orders(False)" in made
