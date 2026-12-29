"""An order told to the application whose project it is for carries no supplier
or price; a key reads only its own application's rows (J77, D-1424)."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.machine_auth import CONNECTION_KEY_APPLICATION
from dotmac_procurement import order_share, sources, their_orders


def test_the_list_says_nothing_else() -> None:
    assert order_share._FIELDS == {
        "number",
        "status",
        "ordered_on",
        "expected_on",
        "project",
    }


@pytest.mark.parametrize("application", ["sub", CONNECTION_KEY_APPLICATION])
def test_a_key_reads_only_what_is_told_under_its_name(application: str) -> None:
    principal = SimpleNamespace(application=application, tenant_id=uuid4())
    clause = order_share.DECLARATION.rows_for(None, principal)
    said = clause.compile()
    assert "application = " in str(said)
    assert list(said.params.values()) == [application]


def _take(monkeypatch, project):
    added: list = []
    db = SimpleNamespace(
        scalar=lambda _: None,
        add=added.append,
        flush=lambda: None,
    )
    rows = []
    if project is not None:
        rows = [{"id": str(project.id), "code": project.code, "name": project.name}]
    reader = SimpleNamespace(page=lambda *_: SimpleNamespace(rows=rows))
    monkeypatch.setattr(
        their_orders, "installed_record", lambda _: SimpleNamespace(reader=reader)
    )
    record = {
        "number": "PO-1",
        "status": "approved",
        "ordered_on": "2030-02-01",
        "project": str(uuid4() if project is None else project.id),
    }
    message = SimpleNamespace(
        tenant_id=uuid4() if project is None else project.tenant_id,
        installation_id=uuid4(),
        payload={"id": "3", "source_application": "erp", "record": record},
    )
    their_orders.take(db, message)
    return added


def test_an_order_for_our_project_is_kept_under_it(monkeypatch) -> None:
    project = SimpleNamespace(id=uuid4(), tenant_id=uuid4(), code="P-1", name="Mast")
    (row,) = _take(monkeypatch, project)
    assert row.project_id == project.id and row.ordered_on == date(2030, 2, 1)


def test_an_order_for_no_project_of_ours_is_not_kept(monkeypatch) -> None:
    assert _take(monkeypatch, None) == []


def test_over_another_connection_it_is_the_same_row(monkeypatch) -> None:
    row = SimpleNamespace(removed=False, read_at=None)
    asked: list = []
    added: list = []
    db = SimpleNamespace(
        scalar=lambda said: asked.append(said) or row,
        add=added.append,
        flush=lambda: None,
    )
    message = SimpleNamespace(
        tenant_id=uuid4(),
        installation_id=uuid4(),
        payload={"id": "9", "source_application": "erp", "deleted": True},
    )
    their_orders.take(db, message)
    looked_for = asked[0].compile().params.values()
    assert "erp" in looked_for and message.installation_id not in looked_for
    assert row.removed and not added


@pytest.mark.parametrize("own", [None, "chosen"])
def test_what_is_made_from_a_request_takes_its_project(own: str | None) -> None:
    tenant, wanted, chosen = uuid4(), uuid4(), uuid4()
    request = SimpleNamespace(tenant_id=tenant, project_id=wanted, project_name="Mast")
    row = SimpleNamespace(
        tenant_id=tenant,
        source_requisition_id=uuid4(),
        project_id=chosen if own else None,
        project_name="Own" if own else None,
    )
    sources.carry_project(SimpleNamespace(get=lambda *_: request), row)
    assert row.project_id == (chosen if own else wanted)
    assert row.project_name == ("Own" if own else "Mast")


def test_nothing_is_taken_from_another_company_s_request() -> None:
    request = SimpleNamespace(tenant_id=uuid4(), project_id=uuid4(), project_name="X")
    row = SimpleNamespace(
        tenant_id=uuid4(), source_requisition_id=uuid4(), project_id=None
    )
    sources.carry_project(SimpleNamespace(get=lambda *_: request), row)
    assert row.project_id is None
