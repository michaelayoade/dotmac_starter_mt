"""What keeps a billing account open is named; nothing is refused silently."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import account_closing
from dotmac_billing.errors import BillingRuleViolation
from dotmac_billing.manifest import module
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Absence
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import account_holds


class _Nothing:
    """A database with no rows and no money."""

    def scalars(self, *args: object) -> list[object]:
        return []

    def scalar(self, *args: object) -> object:
        return 0


def test_what_another_module_keeps_running_is_named(monkeypatch) -> None:
    holder = SimpleNamespace(holds=lambda *a: ("subscription S-1 is running",))
    monkeypatch.setattr(
        account_closing,
        "active_contributions",
        lambda point: (SimpleNamespace(target=holder),),
    )
    account = SimpleNamespace(id=uuid4(), currency="NGN", minor_units=2)
    found = account_closing.obstacles(_Nothing(), uuid4(), account)
    assert found == ("subscription S-1 is running",)


def test_unused_money_is_named_with_its_amount(monkeypatch) -> None:
    class _Money(_Nothing):
        def scalar(self, *args: object) -> object:
            return 100

    monkeypatch.setattr(account_closing, "active_contributions", lambda point: ())
    account = SimpleNamespace(id=uuid4(), currency="NGN", minor_units=2)
    found = account_closing.obstacles(_Money(), uuid4(), account)
    assert "unused money of NGN 100.00" in found


def test_money_asked_back_and_a_charge_without_invoice_keep_it_open(
    monkeypatch,
) -> None:
    class _Owed(_Nothing):
        def scalar(self, statement: object, *args: object) -> object:
            if statement is account_closing._ASKED_BACK:
                return 40
            if statement is account_closing._UNBILLED:
                return 1
            return 0

    monkeypatch.setattr(account_closing, "active_contributions", lambda point: ())
    account = SimpleNamespace(id=uuid4(), currency="NGN", minor_units=2)
    assert account_closing.obstacles(_Owed(), uuid4(), account) == (
        "money of NGN 40.00 is still to be paid back",
        "a charge is not invoiced yet",
    )


def test_a_switched_off_module_is_still_asked() -> None:
    (point,) = [
        p
        for p in module.extension_points
        if p.name == account_closing.ACCOUNT_HOLDS_POINT
    ]
    assert point.absent is Absence.STILL_ASKED


def test_waiting_charges_keep_an_account_open(monkeypatch) -> None:
    class _Waiting(_Nothing):
        def scalar(self, *args: object) -> object:
            return uuid4()

    monkeypatch.setattr(
        account_holds,
        "get_paid_time_changes",
        stand_in(account_holds.get_paid_time_changes, lambda *a, **k: ()),
    )
    assert account_holds.HOLDS.holds(_Waiting(), uuid4(), uuid4()) == (
        "a charge is waiting for money or for a look",
        "a charge is waiting for its invoice",
        "a charge can't be charged: try again or stop it",
    )


def test_an_account_is_not_closed_before_its_last_invoice(monkeypatch) -> None:
    account = SimpleNamespace(id=uuid4(), closed_on=None)
    monkeypatch.setattr(
        account_closing,
        "_account",
        stand_in(account_closing._account, lambda *a: account),
    )
    monkeypatch.setattr(
        account_closing,
        "today",
        stand_in(account_closing.today, lambda *a: date(2027, 3, 1)),
    )
    monkeypatch.setattr(
        account_closing,
        "last_invoice_day",
        stand_in(account_closing.last_invoice_day, lambda *a: date(2027, 2, 1)),
    )
    value = SimpleNamespace(billing_account_id=account.id, day=date(2027, 1, 31))
    with pytest.raises(BillingRuleViolation):
        account_closing.close_account(None, TenantScope(uuid4()), value)


def test_a_closed_account_is_left_out_before_counting(monkeypatch) -> None:
    from dotmac_sales import billed
    from dotmac_subscriptions import actions

    closed, running = uuid4(), uuid4()
    for owner, name in ((billed, "account_is_closed"), (actions, "account_closed")):
        monkeypatch.setattr(owner, name, lambda db, t, one: one == closed)
    held = [(closed, "NGN"), (running, "NGN")]
    monkeypatch.setattr(
        billed, "accounts_of", stand_in(billed.accounts_of, lambda *a: held)
    )
    order = SimpleNamespace(customer_ref=uuid4(), currency="NGN")
    ctx = SimpleNamespace(db=None, tenant_id=uuid4())
    assert billed._billing_account(ctx, order) == running
    # the two places of subscriptions
    assert actions.open_of(None, ctx.tenant_id, [closed, running]) == [running]
    assert actions.open_of(None, ctx.tenant_id, [closed]) is None
    assert actions.open_of(None, ctx.tenant_id, []) == []


def test_an_ended_subscription_with_days_to_bill_keeps_it_open() -> None:
    from dotmac_subscriptions.account_holds import RUNNING

    answers = iter(([], [("S-7", "Fibre")]))
    db = SimpleNamespace(execute=lambda _query: next(answers))
    (said,) = RUNNING.holds(db, uuid4(), uuid4())
    assert "S-7" in said and "send the final bill" in said


def test_a_charge_after_closing_is_kept_with_its_reason(monkeypatch) -> None:
    from dotmac_billing import DocumentsRefused
    from dotmac_money_flows import charging

    monkeypatch.setattr(charging, "_taken", stand_in(charging._taken, lambda *a: None))
    monkeypatch.setattr(
        charging,
        "account_is_closed",
        stand_in(charging.account_is_closed, lambda *a: True),
    )
    charge = SimpleNamespace(key=None, billing_account_id=uuid4())
    with pytest.raises(DocumentsRefused) as refused:
        charging._asked(None, TenantScope(uuid4()), charge)
    assert "closed" in refused.value.said
