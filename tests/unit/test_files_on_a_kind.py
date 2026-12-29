"""A file on a record of a module's kind is kept under the kind's full name."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_files import (
    FilePolicy,
    InvalidRecordRef,
    LocalDiskStorageProvider,
    access,
    may_see_file,
    outsiders,
    own,
)
from dotmac_files.models import TenantFileHold, TenantFileLink, TenantStoredFile
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.settings_models import DomainSetting
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

NOW = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)
PDF = b"%PDF-1.7\nbody\nstartxref\n9\n%%EOF\n"
SCOPE = TenantScope(uuid.uuid4())
PERSON = uuid.uuid4()


class _Base(DeclarativeBase):
    pass


class Visit(_Base):
    __tablename__ = "visit"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column()


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_files": None}},
    )
    DomainSetting.__table__.create(engine)  # the company's zone

    @event.listens_for(engine, "connect")
    def _locks(connection, _record) -> None:  # type: ignore[no-untyped-def]
        connection.create_function("hashtext", 1, lambda value: 1)
        connection.create_function("pg_advisory_xact_lock", 1, lambda value: None)

    for model in (TenantStoredFile, TenantFileLink, TenantFileHold, Visit):
        model.__table__.create(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def test_a_file_is_added_listed_and_opened(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kind = SimpleNamespace(
        code="visit", files=(), shown=(), read="fieldwork.visits.read"
    )
    visit = type("_Model", (), {"__kind__": kind})
    visit.id, visit.tenant_id = Visit.id, Visit.tenant_id  # type: ignore[attr-defined]
    item = SimpleNamespace(code="fieldwork.visit", model=visit)
    monkeypatch.setattr(access, "loaded_resources", lambda: (item,))
    monkeypatch.setattr(access, "_ids_seen", lambda *a: [])
    monkeypatch.setattr(
        access,
        "get_file_use",
        lambda code: SimpleNamespace(download_permission=None, download_check=None),
    )
    monkeypatch.setattr(
        own, "upload_provider", lambda *a, **k: LocalDiskStorageProvider(tmp_path)
    )
    policy = FilePolicy(
        max_bytes=1024,
        allowed_extensions=frozenset({".pdf"}),
        allowed_media_types=frozenset({"application/pdf"}),
    )
    monkeypatch.setattr(outsiders, "file_policy", lambda *a, **k: policy)
    record = Visit(id=uuid.uuid4(), tenant_id=SCOPE.tenant_id)
    db.add(record)
    db.flush()
    ctx = SimpleNamespace(
        db=db, tenant_id=SCOPE.tenant_id, actor_id=str(PERSON), now=NOW
    )

    file_id = own.staff_add(ctx, item.code, record.id, [PDF], lambda lock: None)

    listed = own.staff_links(ctx, item.code, record.id)
    assert [(found, staff) for found, _, staff in listed] == [(file_id, True)]
    assert may_see_file(
        db,
        scope=SCOPE,
        record_type=item.code,
        record_id=record.id,
        file_id=file_id,
        person_id=PERSON,
        holds=lambda code: code == kind.read,
    )
    assert db.scalar(select(TenantFileLink.record_type)) == "fieldwork.visit"
    # the kind's code alone is not a record type: nothing was kept under it
    with pytest.raises(InvalidRecordRef):
        own.staff_add(ctx, kind.code, record.id, [PDF], lambda lock: None)


def test_a_file_added_on_a_page_starts_at_ten_megabytes() -> None:
    for kind in (own.OWN_FILES, own.STAFF_FILES):
        assert kind.use.max_bytes == 10 * 1024 * 1024
        assert kind.use.max_bytes_ceiling == 20 * 1024 * 1024
