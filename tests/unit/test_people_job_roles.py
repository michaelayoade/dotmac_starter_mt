"""A job's roles are a proposal: nothing is given without a confirmation."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_people import job_roles


@pytest.fixture(autouse=True)
def _company_days(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        job_roles.work, "day_of", lambda db, tenant: datetime.now(UTC).date()
    )


def test_without_a_road_there_is_no_role_to_propose(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(job_roles, "active_contributions", lambda point: ())
    ctx: Any = SimpleNamespace(db=None, tenant_id=uuid4())
    assert job_roles.role_options(ctx) == []
    with pytest.raises(ConflictError):
        job_roles.add(ctx, uuid4(), {"role_code": "hr", "designation_id": uuid4()})


def test_only_what_is_not_held_is_proposed() -> None:
    road: Any = SimpleNamespace(
        roles=lambda db, tenant: [("buyer", "Buyer"), ("clerk", "Clerk")],
        held=lambda db, tenant, party: {"clerk"},
    )
    db = SimpleNamespace(scalars=lambda query: ["buyer", "clerk"])
    ctx: Any = SimpleNamespace(db=db, tenant_id=uuid4())
    employee: Any = SimpleNamespace(designation_id=uuid4(), party_id=uuid4())
    assert job_roles.to_give(ctx, road, employee) == [("buyer", "Buyer")]


def test_nobody_sets_up_their_own(monkeypatch: pytest.MonkeyPatch) -> None:
    person = uuid4()
    employee = SimpleNamespace(tenant_id=None, party_id=person, status="active")
    monkeypatch.setattr(
        job_roles,
        "is_super_administrator",
        stand_in(job_roles.is_super_administrator, lambda *a: False),
    )
    road = SimpleNamespace(invite=print, give=print)
    monkeypatch.setattr(job_roles, "_road", lambda: road)
    db = SimpleNamespace(get=lambda *a, **k: employee)
    ctx: Any = SimpleNamespace(db=db, tenant_id=None, actor_id=str(person))
    with pytest.raises(ConflictError, match="Somebody else"):
        job_roles.set_up(ctx, str(uuid4()), {})


@pytest.mark.parametrize(("allowed", "waits"), [(False, True), (True, False)])
def test_roles_wait_for_the_start_day_unless_the_company_says(
    monkeypatch: pytest.MonkeyPatch, allowed: bool, waits: bool
) -> None:
    monkeypatch.setattr(job_roles, "resolve", lambda *a, **k: allowed)
    start = date.today() + timedelta(days=30)
    ctx: Any = SimpleNamespace(db=None, tenant_id=uuid4())
    employee: Any = SimpleNamespace(date_of_joining=start)
    assert job_roles._later(ctx, employee) == (start if waits else None)
