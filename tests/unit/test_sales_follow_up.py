"""Follow-ups and the look for doubles before an account is opened (not run)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_projects.contracts import TaskCreate
from dotmac_projects.models import ProjectTask
from dotmac_sales.definitions import LEAD, ORDER, _AskStaff
from dotmac_sales.doubles import lookalikes
from dotmac_sales.follow_ups import _Tasks, module_with_follow_ups


def _actions(resource: object) -> set[str]:
    spec = resource.kind.declared.spec  # type: ignore[attr-defined]
    return {one.code for one in spec.actions}


def test_a_lead_has_a_follow_up_and_a_spoke_with_them() -> None:
    assert {"follow_up", "in_touch"} <= _actions(LEAD)


def test_a_quote_that_names_its_customer_opens_no_account() -> None:
    quote = SimpleNamespace(customer_id=uuid4(), lead_id=None)
    assert lookalikes(None, quote) == []  # type: ignore[arg-type]


def test_the_customers_own_acceptance_opens_no_account_when_unsure() -> None:
    assert _AskStaff().customer_for(None, party_id=uuid4()) is None


def test_staff_say_who_it_is_on_the_order() -> None:
    assert "who" in _actions(ORDER)


def test_a_task_says_what_it_is_about_and_nobody_types_it() -> None:
    kept = TaskCreate(project_id=None, title="Call", about=("lead", uuid4()))
    assert kept.about is not None and kept.about[0] == "lead"
    columns = ProjectTask.__table__.columns
    assert {"about_kind", "about_id"} <= set(columns.keys())


def test_planning_a_follow_up_asks_the_leads_right_alone() -> None:
    (leads,) = (s for s in module_with_follow_ups.lists if s.code == "sales.lead")
    (press,) = (a for a in leads.actions if a.code == "follow_up")

    assert "projects." not in str(press.permission)


@pytest.mark.parametrize("may", [True, False])
def test_whoever_has_the_lead_needs_staff_pages(monkeypatch, may: bool) -> None:
    from dotmac_sales import follow_ups

    asked: list[str] = []
    monkeypatch.setattr(
        follow_ups,
        "authorize_party",
        lambda db, tenant, party, code: asked.append(code) or may,
    )
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda model, key: object()), tenant_id=uuid4()
    )

    assert _Tasks().can_see(ctx, uuid4()) is may
    assert asked == ["web.portal.staff.access"]
