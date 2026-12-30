"""A comment shown outside names each audience, and can be taken back for good."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_kernel.record_comments import CommentRefused
from dotmac_records import comments
from dotmac_records.models import RecordComment, RecordCommentRevision
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT, WRITER, RECORD = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
KIND = "sales.order"


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_records": None}},
    )
    for model in (RecordComment, RecordCommentRevision):
        model.__table__.create(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def test_each_audience_sees_its_own_and_hidden_stays_hidden(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    said: list[dict[str, object]] = []
    monkeypatch.setattr(comments, "_on", lambda ctx, kind: True)
    monkeypatch.setattr(comments, "_window", lambda ctx: timedelta(minutes=15))
    monkeypatch.setattr(comments, "write_audit_event", lambda db, **k: said.append(k))
    ctx = SimpleNamespace(
        db=db,
        tenant_id=TENANT,
        actor_id=str(WRITER),
        now=datetime(2026, 12, 27, tzinfo=UTC),
    )
    comments._add(ctx, KIND, RECORD, "For the reseller", ["reseller"])
    comments._add(ctx, KIND, RECORD, "Ours", [])

    def seen(audience: str) -> list[str]:
        return [c.body for c in comments._listed(ctx, KIND, RECORD, audience)]

    assert seen("reseller") == ["For the reseller"]
    assert seen("customer") == []
    assert len(seen("")) == 2
    shown = next(c for c in comments._listed(ctx, KIND, RECORD, "") if c.audiences)
    # somebody else, long after: hiding is not the writer's alone
    ctx.actor_id, ctx.now = str(uuid.uuid4()), ctx.now + timedelta(days=30)
    comments._hide(ctx, KIND, RECORD, shown.id)
    assert seen("reseller") == []
    assert len(seen("")) == 2
    assert said[0]["actor_id"] == ctx.actor_id and said[0]["entity_type"] == KIND
    with pytest.raises(CommentRefused):
        comments._hide(ctx, KIND, RECORD, shown.id)
