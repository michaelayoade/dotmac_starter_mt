"""A change of plan: its history, its table and what the run may do for it."""

from __future__ import annotations

import inspect
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from dotmac_kernel.lists import STAFF
from dotmac_services.contracts import CauseKind, ServiceStatus
from dotmac_services.rules import status_of
from dotmac_subscriptions import charges, jobs, plan_change, plan_partner
from dotmac_subscriptions.manifest import module
from dotmac_subscriptions.models import TENANT_TABLES

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def test_the_change_is_in_the_history_and_its_table_is_kept_apart() -> None:
    assert plan_change.PLAN_CHANGED_EVENT in module.audit_actions
    assert "subscription_plan_changes" in TENANT_TABLES


def test_the_run_that_books_a_change_may_credit() -> None:
    run = next(job for job in module.jobs if job.code == "charge_run")
    assert "billing.invoice.credit" in run.permissions


def test_a_change_request_finds_who_keeps_plans() -> None:
    points = [c.point for c in module.contributions]
    assert "service_changes.plans" in points
    assert plan_partner.PLANS.can_change()


def test_a_smaller_price_comes_off_the_newest_invoice_first() -> None:
    parts = [
        charges._Part("original", Decimal(100), Decimal(100), 0),
        charges._Part("upgrade", Decimal(50), Decimal(50), 3),
    ]
    taken = charges._take(parts, Decimal(70))
    assert [(part.key, share) for part, share in taken] == [
        ("upgrade", Decimal(50)),
        ("original", Decimal(20)),
    ]
    assert [part.left for part in parts] == [Decimal(80), Decimal(0)]


def test_money_never_stops_a_service_that_is_kept_on() -> None:
    held = [CauseKind.NOT_PAID]
    on = status_of(
        started=True, ended=False, open_causes=held, overridden=False, keeps_on=True
    )
    off = status_of(started=True, ended=False, open_causes=held, overridden=False)
    assert (on, off) == (ServiceStatus.ACTIVE, ServiceStatus.SUSPENDED)


def test_every_job_of_subscriptions_says_who_is_asking() -> None:
    """D-379: a context without an audience fails at a job's first run."""
    ctx = jobs._job_context(None, uuid4(), "job:subscriptions.charge_run", NOW)
    assert (ctx.audience, ctx.actor, ctx.permissions) == (STAFF, None, frozenset())
    source = inspect.getsource(jobs)
    assert source.count("ListContext(") == 1  # the one in _job_context
