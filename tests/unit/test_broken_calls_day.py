"""The company's day, asked with its moment (D-1802).
Each case goes through the caller; what is stood in for lies below the call or
has its real signature."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_approvals import lists, put_aside
from dotmac_customers import legal
from dotmac_kernel import display
from dotmac_kernel.lists import ActionRefused
from dotmac_projects import team_time

_NOW = datetime(2027, 3, 15, 12, tzinfo=UTC)


@pytest.fixture
def zone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The company's zone only: ``company_day`` itself is the real one."""
    monkeypatch.setattr(
        display, "load_display", lambda db, tenant_id: SimpleNamespace(timezone=UTC)
    )


def test_what_is_still_aside_is_read(zone: None) -> None:
    until = date(2100, 1, 1)
    found = SimpleNamespace(tuples=lambda: SimpleNamespace(all=lambda: [("a", until)]))
    db: Any = SimpleNamespace(execute=lambda _statement: found)
    assert put_aside.held(db, uuid4(), uuid4()) == {"a": until}


def test_putting_aside_until_a_past_day_is_refused(zone: None) -> None:
    ctx: Any = SimpleNamespace(db=None, tenant_id=uuid4(), now=_NOW)
    with pytest.raises(ActionRefused):
        lists._set_aside(ctx, str(uuid4()), {"until": "2027-03-15"}, None)


def test_the_legal_page_in_force_is_read(zone: None) -> None:
    version = object()
    db: Any = SimpleNamespace(scalar=lambda _statement: version)
    assert legal.current(db, uuid4(), "terms") is version


def test_a_leaders_team_time_is_read(
    zone: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = uuid4()
    reads = iter([[(person, "Ada")], []])

    def execute(_statement: Any) -> Any:
        rows = next(reads)
        return SimpleNamespace(tuples=lambda: SimpleNamespace(all=lambda: rows))

    monkeypatch.setattr(team_time, "my_team", lambda ctx: SimpleNamespace(led={person}))
    monkeypatch.setattr(team_time, "_HOURS", [])
    ctx: Any = SimpleNamespace(
        db=SimpleNamespace(execute=execute), tenant_id=uuid4(), now=_NOW
    )
    query = SimpleNamespace(filter_value=lambda _k: "", search="", sort_dir="asc")
    rows = team_time.TeamTimeReader()._all(ctx, query)
    assert [row["name"] for row in rows] == ["Ada"]
