"""Billing says money is due on an invoice; money flows queues the balance pass.

Written, not run.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import dotmac_durable_timers
from dotmac_billing import money_due
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import jobs


def test_every_partner_is_told_for_a_tenant_only(monkeypatch) -> None:
    told: list[tuple[object, ...]] = []
    partner = SimpleNamespace(
        target=SimpleNamespace(money_due=lambda db, *said: told.append(said))
    )
    monkeypatch.setattr(money_due, "active_contributions", lambda point: (partner,))
    scope, document, cause = TenantScope(uuid4()), uuid4(), uuid4()
    money_due.money_due(None, object(), "issued", document, cause)
    assert told == []
    money_due.money_due(None, scope, "issued", document, cause)
    assert told == [(scope.tenant_id, "issued", document, cause)]


def test_one_pass_is_queued_for_each_cause(monkeypatch) -> None:
    queued: list[dict] = []
    monkeypatch.setattr(
        dotmac_durable_timers, "enqueue_task", lambda db, **said: queued.append(said)
    )
    tenant, document, cause = uuid4(), uuid4(), uuid4()
    jobs.BALANCE_AFTER.money_due(None, tenant, "withheld", document, cause)
    (one,) = queued
    assert one["task"] == "money_flows:balance"
    assert one["dedupe_key"] == f"money_flows.balance:withheld:{cause}"
    assert one["args"].document_id == document


def test_a_taken_back_discharge_pays_nothing(monkeypatch) -> None:
    monkeypatch.setattr(jobs, "_settle_ports", [object()])
    monkeypatch.setattr(
        jobs,
        "get_withholding_discharge_record",
        stand_in(
            jobs.get_withholding_discharge_record,
            lambda *args, **kwargs: SimpleNamespace(reverses_discharge_id=uuid4()),
        ),
    )
    called: list[object] = []
    monkeypatch.setattr(
        jobs,
        "apply_balance_on_withholding_accepted",
        stand_in(
            jobs.apply_balance_on_withholding_accepted,
            lambda *args, **kwargs: called.append(kwargs),
        ),
    )
    args = jobs.BalanceArgs(kind="withheld", document_id=uuid4(), cause_id=uuid4())
    jobs.balance(None, args, SimpleNamespace(tenant_id=uuid4()))
    assert called == []


def test_money_that_came_in_pays_from_the_account(monkeypatch) -> None:
    said: list[tuple] = []
    monkeypatch.setattr(
        jobs,
        "apply_balance_on_money_received",
        stand_in(
            jobs.apply_balance_on_money_received,
            lambda db, **kw: said.append(
                (kw["billing_account_id"], kw["settlement_id"])
            ),
        ),
    )
    monkeypatch.setattr(jobs, "_settle_ports", [object()])
    account, settlement = uuid4(), uuid4()
    args = jobs.BalanceArgs(kind="received", document_id=account, cause_id=settlement)
    jobs.balance(None, args, SimpleNamespace(tenant_id=uuid4()))
    assert said == [(account, settlement)]
