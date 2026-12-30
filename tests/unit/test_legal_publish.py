"""Nobody is asked to accept a text whose paper they can't open."""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_customers import legal
from dotmac_kernel import display
from dotmac_kernel.audit_record import (
    StatusByAction,
    _steps_by_action,
    write_fields,
)
from dotmac_kernel.lists import ActionRefused


@pytest.fixture(autouse=True)
def _as_in_a_command() -> Any:
    """The steps run inside their own command, which holds the table open."""
    with _steps_by_action([legal.LegalVersion.__table__]):
        yield


@pytest.mark.parametrize(
    ("asks", "public", "has_file", "refused"),
    [
        (True, False, True, True),
        (True, True, True, False),
        (True, False, False, False),
        (False, False, True, False),
    ],
)
def test_publishing_with_a_paper_nobody_could_open(
    monkeypatch: pytest.MonkeyPatch,
    asks: bool,
    public: bool,
    has_file: bool,
    refused: bool,
) -> None:
    tenant_id = uuid4()
    row: Any = SimpleNamespace(
        tenant_id=tenant_id,
        id=uuid4(),
        status="draft",
        page="terms",
        effective_from=date(2026, 1, 2),
        asks_acceptance=asks,
        anyone_reads=public,
    )
    ctx: Any = SimpleNamespace(
        tenant_id=tenant_id,
        actor_id=str(uuid4()),
        now=datetime(2026, 1, 1, 12, tzinfo=UTC),
        actor=SimpleNamespace(id=uuid4()),
        can=lambda _right: True,
        db=SimpleNamespace(get=lambda *a: row, flush=lambda: None),
    )
    # below company_day, so that the step's own call of it is the real one
    monkeypatch.setattr(
        display, "load_display", lambda db, tenant_id: SimpleNamespace(timezone=UTC)
    )
    monkeypatch.setattr(legal, "write_audit_event", lambda *a, **k: None)
    monkeypatch.setattr(
        legal, "_files", lambda *a: [(uuid4(), "paper.pdf")] if has_file else []
    )
    if refused:
        with pytest.raises(ActionRefused):
            legal._publish_step(ctx, row.id, key=None)
        assert row.status == "draft"
    else:
        legal._publish_step(ctx, row.id, key=None)
        assert row.status == "published"


@pytest.mark.parametrize(
    ("status", "asks", "has_file", "newer", "refused"),
    [
        ("published", True, True, False, True),
        ("published", True, True, True, False),
        ("withdrawn", True, True, False, False),
        ("published", True, False, False, False),
        ("published", False, True, False, False),
        ("draft", True, True, False, False),
    ],
)
def test_closing_a_text_with_a_paper(
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    asks: bool,
    has_file: bool,
    newer: bool,
    refused: bool,
) -> None:
    tenant_id = uuid4()
    row: Any = SimpleNamespace(
        tenant_id=tenant_id,
        id=uuid4(),
        status=status,
        page="terms",
        effective_from=date(2026, 1, 2),
        created_at=date(2026, 1, 2),
        asks_acceptance=asks,
        anyone_reads=True,
    )
    other = SimpleNamespace(
        effective_from=date(2026, 2, 1), created_at=date(2026, 2, 1)
    )
    ctx: Any = SimpleNamespace(
        tenant_id=tenant_id,
        db=SimpleNamespace(get=lambda *a, **k: row),
    )
    monkeypatch.setattr(legal, "current", lambda *a: other if newer else row)
    monkeypatch.setattr(
        legal, "_files", lambda *a: [(uuid4(), "paper.pdf")] if has_file else []
    )
    if refused:
        with pytest.raises(ActionRefused):
            legal._change(ctx, row.id, {"anyone_reads": False})
        assert row.anyone_reads
    else:
        legal._change(ctx, row.id, {"anyone_reads": False})
        assert not row.anyone_reads


def test_a_form_never_writes_the_status() -> None:
    row: Any = SimpleNamespace(title="Terms", status="draft")
    with pytest.raises(StatusByAction):
        write_fields(legal.LegalVersion, row, {"title": "New", "status": "published"})
    assert (row.title, row.status) == ("Terms", "draft")
