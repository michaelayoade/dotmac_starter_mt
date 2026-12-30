"""A service another system charges: the one place money reads a charge back
answers nothing for it, for every shape of key, so money flows can't ask it.

Not run: testing is off."""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import charges, jobs, money, sold

from tests.subscription_charges import patch_charges

TENANT = uuid.uuid4()


def _contract(marked: bool) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        status="active",
        count_rule=None,
        started_on=None,
        held_for_payment=False,
        once_stop=None,
        setup_asked_again=[],
        charged_elsewhere=marked,
    )


@pytest.mark.parametrize("again", [0, 1], ids=["period", "asked again"])
def test_a_period_is_not_read_back(again: int) -> None:
    contract = _contract(True)
    asked = SimpleNamespace(contract_id=contract.id, again=again)
    db = SimpleNamespace(
        scalars=lambda *a: SimpleNamespace(one_or_none=lambda: asked),
        get=lambda *a: contract,
    )
    key = charges._key(uuid.uuid4(), 1, again)

    assert charges.read_charge(db, TENANT, key) is None


@pytest.mark.parametrize("marked", [True, False])
def test_the_difference_of_a_plan_change(monkeypatch, marked: bool) -> None:
    contract = _contract(marked)
    change = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        contract_id=contract.id,
        state="waiting",
        asked_again=[],
        asked_spans=None,
    )
    charge = SimpleNamespace()
    patch_charges(monkeypatch, "change_charge", lambda *a: charge)
    patch_charges(monkeypatch, "_version_of", lambda *a: charge)
    patch_charges(monkeypatch, "_used_only", lambda *a: charge)
    db = SimpleNamespace(
        get=lambda model, _id: (
            change if model.__name__ == "SubscriptionPlanChange" else contract
        )
    )

    read = charges.read_charge(db, TENANT, charges._key(change.id, 0))

    assert read is (None if marked else charge)


@pytest.mark.parametrize("marked", [True, False])
def test_the_one_time_price(monkeypatch, marked: bool) -> None:
    contract = _contract(marked)
    charge = SimpleNamespace()
    patch_charges(monkeypatch, "_setup_charge", lambda *a: charge)
    patch_charges(monkeypatch, "_version_of", lambda *a: charge)
    db = SimpleNamespace(get=lambda *a: contract)

    read = charges.read_charge(db, TENANT, charges._setup_key(contract.id))

    assert read is (None if marked else charge)


def test_it_starts_on_installation_without_money(monkeypatch) -> None:
    contract = _contract(True)
    contract.status, contract.count_rule = "waiting", "works"
    contract.billing_account_id = None
    pressed: list[str] = []
    patch_charges(
        monkeypatch, "carry_out", lambda _c, _m, step, *a, **k: pressed.append(step)
    )
    ctx = SimpleNamespace(
        db=SimpleNamespace(scalar=lambda *a: contract), tenant_id=TENANT
    )

    assert charges.start_installed(ctx, contract.id, object()) is True
    assert pressed == ["activate"]


def test_a_paid_extra_gives_what_it_adds(monkeypatch) -> None:
    patch_charges(monkeypatch, "_setting", lambda *a: True)
    db = SimpleNamespace(get=lambda *a: _contract(True))

    assert charges.add_on_on(db, TENANT, uuid.uuid4(), uuid.uuid4(), object()) is True


def test_it_starts_on_its_start_day_without_money(monkeypatch) -> None:
    contract = _contract(True)
    contract.not_charged = None
    pressed: list[str] = []
    monkeypatch.setattr(
        jobs,
        "due_to_start_elsewhere",
        stand_in(jobs.due_to_start_elsewhere, lambda *a: [contract.id]),
    )
    monkeypatch.setattr(
        jobs, "_job_context", stand_in(jobs._job_context, lambda *a: object())
    )
    monkeypatch.setattr(
        jobs, "_cannot_start", stand_in(jobs._cannot_start, lambda *a: False)
    )
    monkeypatch.setattr(
        jobs, "carry_out", lambda _c, _m, step, *a, **k: pressed.append(step)
    )
    db = SimpleNamespace(get=lambda *a: contract)
    sessions = SimpleNamespace(transaction=lambda: nullcontext(db))
    counted = {"failed": 0}

    jobs.start_elsewhere(sessions, TENANT, "job", object(), counted, set())

    assert (pressed, counted) == (["activate"], {"failed": 0})


@pytest.mark.parametrize(
    "marked, words",
    [(True, "Charged elsewhere"), (False, "Billed with the subscription")],
)
def test_the_order_line_says_who_charges(monkeypatch, marked, words) -> None:
    monkeypatch.setattr(
        sold, "_contract", stand_in(sold._contract, lambda *a: _contract(marked))
    )

    assert sold.LINE_WORK.said(object(), TENANT, uuid.uuid4()) == words
    if marked:  # nothing of the order's money is kept for it
        assert sold.LINE_WORK.first_billed(object(), TENANT, uuid.uuid4()) is True


@pytest.mark.parametrize("here", [True, False])
def test_only_who_charges_here_decides_the_mark(monkeypatch, here: bool) -> None:
    monkeypatch.setattr(money, "charged_here", lambda: here)

    said = money.made_here()

    assert said.get("charged_elsewhere", False) is (not here)


def test_ending_it_says_where_the_credit_is_made() -> None:
    words = sold._ending_money(object(), TENANT, _contract(True))

    assert words == "Unused days are credited where it is charged, not here."
