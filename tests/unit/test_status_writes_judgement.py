"""What the judgement of the writes and imports says (written new, not run)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from dotmac_kernel.doctype import kind_of
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionRefused
from dotmac_network_control import desired, reasons
from dotmac_network_control.models import ChangeStatus
from dotmac_payables import supplier_offers, supplier_port, supplier_share
from dotmac_payables.models import SupplierShare
from dotmac_people import birth_dates
from dotmac_projects import project_offers, project_share
from dotmac_projects.models import ProjectShare


def test_without_the_link_no_match_is_made_or_ended(monkeypatch) -> None:
    monkeypatch.setattr(project_offers, "_INTEGRATOR", [])
    monkeypatch.setattr(supplier_port, "_INTEGRATOR", [])
    offer = SimpleNamespace(installation_id=uuid4(), other_id="7")
    with pytest.raises(ActionRefused):
        project_offers._link(None, offer, SimpleNamespace(id=uuid4()))
    with pytest.raises(ActionRefused):
        supplier_offers._link(None, offer, SimpleNamespace(id=uuid4()))


def test_a_supplier_list_is_refused_when_who_to_leave_out_is_unknown(
    monkeypatch,
) -> None:
    monkeypatch.setattr(supplier_port, "_INTEGRATOR", [])
    db = SimpleNamespace(scalar=lambda _: uuid4())  # one supplier is matched
    principal = SimpleNamespace(tenant_id=uuid4(), application="ops")
    with pytest.raises(ConflictError):
        supplier_share._rows_for(db, principal)


def test_without_party_no_birth_date_is_shown_or_asked_for(monkeypatch) -> None:
    monkeypatch.setattr(birth_dates, "_keeper", lambda: None)
    assert birth_dates._born(None, None, [uuid4()], None) == {}
    assert birth_dates.asks_rights() == set()


@pytest.mark.parametrize(
    ("model", "right"),
    [
        (ProjectShare, "projects.project_share.read"),
        (SupplierShare, "payables.supplier_share.read"),
    ],
)
def test_a_list_told_elsewhere_is_defined_and_has_no_steps(model, right) -> None:
    kind = kind_of(model.__table__)
    assert kind is not None and not kind.lifecycle.actions
    assert kind.read == kind.change == right


@pytest.mark.parametrize(
    ("state", "said"),
    [
        (ChangeStatus.WAITING, "replaced_after_handover"),
        (ChangeStatus.UNKNOWN, "replaced_after_handover"),
        (ChangeStatus.APPROVED, "server_gone"),
    ],
)
def test_a_change_already_handed_over_says_so(state, said) -> None:
    change = SimpleNamespace(state=state, operation_ref=None, reason="")
    db = SimpleNamespace(scalars=lambda _: [change])
    desired._end_unanswered(db, None, uuid4(), uuid4(), "server_gone")
    assert change.state is ChangeStatus.NOT_SENT
    assert change.reason == reasons.said(said)


def test_a_project_matched_after_it_was_listed_is_told_as_gone(monkeypatch) -> None:
    project = SimpleNamespace(id=uuid4(), is_active=True)
    row = SimpleNamespace(deleted_at=None, id=project.id)
    answers = iter(
        [
            SimpleNamespace(all=lambda: [project]),
            SimpleNamespace(all=lambda: [row]),
        ]
    )
    db = SimpleNamespace(scalars=lambda _: next(answers), flush=lambda: None)
    monkeypatch.setattr(project_share, "matched", lambda *_: {project.id})
    monkeypatch.setattr(project_share, "company_zone", lambda *_: ZoneInfo("UTC"))
    assert project_share.refresh(db, uuid4()) == 0
    assert row.deleted_at is not None
