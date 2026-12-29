"""A closing nobody did by hand is recorded as the system's, never a person's."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

from dotmac_staff_workspace.access import service


def test_the_history_names_no_person(monkeypatch) -> None:
    written: list[dict] = []
    monkeypatch.setattr(service, "write_audit_event", lambda _, **k: written.append(k))
    linker = uuid4()
    closing = service.SystemClose("books", uuid4(), "7", date(2030, 1, 31), linker)
    service._audit(
        None, SimpleNamespace(id=uuid4()), closing, "x.closed", "party", "p", {}
    )
    row = written[0]
    assert row["actor_type"] == "service" and "actor_party_id" not in row
    assert row["actor_id"] != str(linker) and row["source_application"] == "books"
    assert row["details"]["version"] == "7"
    assert row["details"]["linked_by"] == str(linker)
