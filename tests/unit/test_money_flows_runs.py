"""Money-flows' own job and task, and who may ask for an order's money. Not run
yet."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_money_flows import bind_settle_ports
from dotmac_money_flows._billing_road import actor_of
from dotmac_money_flows.contracts import SettleRefused
from dotmac_money_flows.jobs import settle_ports
from dotmac_money_flows.manifest import module


def test_each_run_holds_only_its_own_rights() -> None:
    (job,) = module.jobs
    assert job.code == "waiting_charges"
    held = {task.code: set(task.permissions) for task in module.tasks}
    assert set(held) == {
        "retry_charge",
        "waiting_step",
        "settled",
        "settle",
        "tell_order",
        "tell_order_failed",
        "settle_failed",
    }
    assert "billing.payment.receive" not in job.permissions
    # what pays a waiting charge holds the job's rights and no more
    assert held["retry_charge"] == held["settled"] == set(job.permissions)
    assert "billing.invoice.issue" not in held["settle"]
    refunds = {"billing.payment.give_back", "billing.invoice.credit"}
    assert not refunds & set(job.permissions).union(*held.values())


def test_a_payment_notice_settles_nothing_until_settling_is_set_up() -> None:
    bind_settle_ports(None)
    with pytest.raises(SettleRefused):
        settle_ports()


def test_nothing_is_asked_of_billing_by_nobody() -> None:
    with pytest.raises(ForbiddenError):
        actor_of(SimpleNamespace(info={}))


def test_the_used_days_of_one_refund_have_one_lasting_name() -> None:
    from dotmac_money_flows import used_days_key

    change = uuid4()
    assert used_days_key(change) == used_days_key(change)
    assert used_days_key(change).source_system == "money_flows"
