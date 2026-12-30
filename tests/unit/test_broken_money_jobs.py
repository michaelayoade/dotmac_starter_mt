"""The inventory runs build their context (D-1826). No database: what reads or
writes is stood in, the context is the real one. Written, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_inventory import requests, sold
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.lists import STAFF


class _Nothing(list):
    def all(self) -> list:
        return []


class _Run:
    """The runner's context: the job takes the outcome class from its module."""

    outcome = JobOutcome


@pytest.mark.parametrize("run", ["requests", "reservations"])
def test_an_inventory_run_asks_as_the_organisation(monkeypatch, run) -> None:
    seen = []
    db = SimpleNamespace(scalars=lambda *a: _Nothing())
    scope = SimpleNamespace(tenant_id=uuid4())
    if run == "requests":
        monkeypatch.setattr(requests, "running_job", lambda: "job")
        monkeypatch.setattr(
            requests, "_issue_waited", lambda ctx, *a: seen.append(ctx) or 0
        )
        requests.requests_job(db, scope, _Run())
    else:
        monkeypatch.setattr(sold, "running_job", lambda: "job")
        monkeypatch.setattr(sold, "starting_conditions", seen.append)
        sold.reserve_job(db, scope, _Run())
    (ctx,) = seen
    assert (ctx.audience, ctx.permissions, ctx.actor) == (STAFF, frozenset(), None)


def test_the_sold_line_task_asks_as_the_organisation(monkeypatch) -> None:
    monkeypatch.setattr(sold, "running_job", lambda: "job")
    assert sold._as_task(None, uuid4()).audience == STAFF
