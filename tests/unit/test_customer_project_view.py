"""What a customer sees of a project: off, under a name written for them, and
closed again when the customer changes. Not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import portal_auth
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_projects import manifest, records
from dotmac_projects.definitions import Milestone
from dotmac_projects.models import Project
from dotmac_projects.settings import CUSTOMERS_SEE, SHOW_SOLD


def _shown(model: type):  # type: ignore[no-untyped-def]
    return next(s for s in model.__kind__.shown if s.audience == CUSTOMER)


def test_nothing_is_shown_until_the_company_says() -> None:
    assert manifest.module.code == "projects"
    assert CUSTOMERS_SEE.default is False and SHOW_SOLD.default is False
    assert portal_auth._SWITCHED[("projects", CUSTOMER)] is CUSTOMERS_SEE
    right = Project.__kind__.audience_right(CUSTOMER)
    assert right not in portal_auth.rights_of(CUSTOMER)


def test_the_customer_reads_no_name_or_code_staff_wrote() -> None:
    shown = _shown(Project)
    assert not {"name", "code", "description", "budget_amount"} & set(shown.fields)
    assert dict(shown.only)["customer_sees"] == (True,)
    assert "canceled" not in dict(_shown(Milestone).only)["status"]


def test_a_project_is_not_marked_without_a_name_for_the_customer() -> None:
    assert [m.names for m in Project.__kind__.must] == [("customer_name",)]


@pytest.mark.parametrize("had", [True, False])
def test_a_changed_customer_closes_what_was_marked(
    monkeypatch: pytest.MonkeyPatch, had: bool
) -> None:
    closed: list[str] = []
    monkeypatch.setattr(
        records, "withdraw_marks", lambda db, t, kind, *a: closed.append(kind)
    )
    row = SimpleNamespace(
        id=uuid4(), customer_id=uuid4() if had else None, customer_sees=True
    )
    db = SimpleNamespace(
        get=lambda *a: row,
        scalars=lambda q: SimpleNamespace(all=lambda: [uuid4()]),
    )
    ctx = SimpleNamespace(db=db, tenant_id=uuid4(), actor_id=str(uuid4()))
    records.change_project(ctx, row.id, {"customer_id": uuid4()})
    assert row.customer_sees is not had
    assert closed == (["projects.project", "projects.milestone"] if had else [])
