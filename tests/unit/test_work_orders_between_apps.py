"""A work order told to another application carries no title, person or money,
and what comes from there stays theirs (J77, D-1424)."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

from dotmac_work_orders import their_work, visit_share


def _db(row=None):
    added: list = []
    db = SimpleNamespace(
        scalar=lambda _: row,
        add=added.append,
        flush=lambda: None,
    )
    return db, added


def _message(tenant_id, **said):
    return SimpleNamespace(
        tenant_id=tenant_id,
        installation_id=uuid4(),
        payload={"id": "9", "source_application": "sub", **said},
    )


def test_the_list_says_nothing_else() -> None:
    assert visit_share._FIELDS == {
        "number",
        "kind",
        "status",
        "project",
        "planned_on",
        "done_on",
    }


def test_the_project_the_integrator_matched_is_named(monkeypatch) -> None:
    tenant = uuid4()
    project = SimpleNamespace(id=uuid4(), tenant_id=tenant, code="P-1", name="Mast")
    rows = [{"id": str(project.id), "code": project.code, "name": project.name}]
    reader = SimpleNamespace(page=lambda *_: SimpleNamespace(rows=rows))
    monkeypatch.setattr(
        their_work, "installed_record", lambda _: SimpleNamespace(reader=reader)
    )
    db, added = _db()
    record = {"number": "WO-1", "planned_on": "2030-02-01", "project": str(project.id)}
    row = their_work.take(db, _message(tenant, record=record))
    # the match is made after the row is kept, as their_work_feed.take does
    their_work.set_project(row, their_work.ours(db, tenant, {str(project.id)}))
    assert added[0].project_id == project.id
    assert added[0].project_number == "P-1"
    assert added[0].planned_on == date(2030, 2, 1)


def test_an_unmatched_project_stays_empty() -> None:
    db, added = _db()
    their_work.take(db, _message(uuid4(), record={"number": "WO-1", "project": None}))
    assert added[0].project_id is None


def test_one_removed_there_is_marked_and_kept() -> None:
    row = SimpleNamespace(removed=False, read_at=None)
    db, added = _db(row=row)
    their_work.take(db, _message(uuid4(), deleted=True))
    assert row.removed and not added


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
        payload={"id": "9", "source_application": "sub", "deleted": True},
    )
    their_work.take(db, message)
    looked_for = asked[0].compile().params.values()
    assert "sub" in looked_for and message.installation_id not in looked_for
    assert row.removed and not added
