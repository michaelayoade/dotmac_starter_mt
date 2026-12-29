"""A sort of project's days give a new project its due day (J45)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_projects import records

NOW = datetime(2030, 1, 7, tzinfo=UTC)


class Held:
    def __init__(self, sort):
        self.sort = sort

    def get(self, model, key):
        return self.sort


@pytest.fixture(autouse=True)
def calendar_days(monkeypatch):
    monkeypatch.setattr(
        records,
        "working_days",
        lambda db, tenant: lambda start, days: start + timedelta(days=days),
    )


def due(sort, tenant):
    return records.target_due(Held(sort), tenant, uuid4(), NOW)


def test_the_sorts_days_give_the_due_day():
    tenant = uuid4()
    sort = SimpleNamespace(tenant_id=tenant, days_to_finish=14)
    assert due(sort, tenant) == NOW + timedelta(days=14)


def test_a_sort_with_no_days_gives_none():
    tenant = uuid4()
    assert due(SimpleNamespace(tenant_id=tenant, days_to_finish=None), tenant) is None


def test_another_companys_sort_is_not_read():
    sort = SimpleNamespace(tenant_id=uuid4(), days_to_finish=14)
    assert due(sort, uuid4()) is None


def test_a_project_of_no_sort_has_none():
    assert records.target_due(Held(None), uuid4(), None, NOW) is None


@pytest.mark.parametrize(("ago", "kept"), [(0, True), (30, False)])
def test_no_due_day_is_made_in_the_past(monkeypatch, ago, kept):
    """A project loaded with an old start would at once be said to be late."""
    made = {}
    monkeypatch.setattr(
        records, "Project", lambda **held: made.update(held) or SimpleNamespace(**held)
    )
    tenant = uuid4()
    held = Held(SimpleNamespace(tenant_id=tenant, days_to_finish=14))
    held.add, held.flush = lambda row: None, lambda: None
    ctx = SimpleNamespace(db=held, tenant_id=tenant, now=NOW)
    started = NOW - timedelta(days=ago)
    records.make_project(
        ctx, uuid4(), {"project_type_id": uuid4(), "starts_at": started}
    )
    assert ("due_at" in made) is kept
