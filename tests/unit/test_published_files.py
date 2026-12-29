"""A file with a published record: who is told of it, who may fetch it, and that
what arrives is what the list named. Written new from the rules, not run."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.machine_auth import MachinePrincipal
from dotmac_kernel.resource_api import (
    MAX_SENT_FILE_BYTES,
    FileTooLargeError,
    ResourceDeclaration,
    ResourceGoneError,
    ResourceScopes,
    ResourceUnavailableError,
    SentFile,
    changes_page,
    read_sent_file,
)
from sqlalchemy import DateTime, Integer, String, Uuid
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

T0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
NOW = T0 + timedelta(minutes=10)
TENANT = uuid.uuid4()
BYTES = b"a made-up page"


class _Base(DeclarativeBase):
    pass


class Paper(_Base):
    __tablename__ = "kit_papers"
    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(String(50), default="p")
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid(), default=lambda: TENANT)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


def _named(content: bytes = BYTES, **over: Any) -> SentFile:
    said = {
        "id": "f1",
        "name": "page.pdf",
        "size": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
    }
    return SentFile(**{**said, **over})


def _declared(
    files: tuple[SentFile, ...] = (_named(),), stored: bytes = BYTES
) -> ResourceDeclaration:
    return ResourceDeclaration(
        name="papers",
        model=Paper,
        scopes=ResourceScopes(read="papers:read", file_read="papers:files"),
        serialize=lambda row: {"id": str(row.id), "name": row.name},
        stamped_by_trigger=True,
        unseen_sessions="horizon_only",
        files=lambda db, principal, row: files,
        file_bytes=lambda db, principal, row, file_id: iter((stored,)),
    )


def _key(*scopes: str, tenant: uuid.UUID = TENANT) -> MachinePrincipal:
    return MachinePrincipal(
        credential_id=uuid.uuid4(),
        tenant_id=tenant,
        label="k",
        application="ops",
        scopes=frozenset(scopes),
    )


BOTH = _key("papers:read", "papers:files")


@pytest.fixture()
def session(db: Session) -> Session:
    _Base.metadata.create_all(db.get_bind())
    return db


def _row(db: Session, *, deleted: bool = False) -> Paper:
    row = Paper(id=uuid.uuid4(), updated_at=T0, deleted_at=T0 if deleted else None)
    db.add(row)
    db.flush()
    return row


def _record(db: Session, declaration: ResourceDeclaration, key: Any) -> Any:
    page = changes_page(db, declaration, principal=key, now=NOW)
    return page.items[0].record


def _read(
    db: Session,
    declaration: ResourceDeclaration,
    record: Any,
    key: MachinePrincipal = BOTH,
    file_id: str = "f1",
) -> tuple[bytes, str]:
    return read_sent_file(
        db, declaration, principal=key, record_id=str(record), file_id=file_id
    )


def test_only_a_key_with_the_file_scope_is_told_of_files(session: Session) -> None:
    _row(session)
    declaration = _declared()

    assert "files" not in _record(session, declaration, _key("papers:read"))
    assert [f["id"] for f in _record(session, declaration, BOTH)["files"]] == ["f1"]


def test_a_list_without_files_says_none(session: Session) -> None:
    _row(session)
    plain = replace(
        _declared(),
        scopes=ResourceScopes(read="papers:read"),
        files=None,
        file_bytes=None,
    )

    assert "files" not in _record(session, plain, BOTH)


def test_files_and_the_file_scope_come_together() -> None:
    with pytest.raises(ValueError, match="come together"):
        replace(_declared(), scopes=ResourceScopes(read="papers:read"))


def test_the_file_scope_is_its_own() -> None:
    with pytest.raises(ValueError, match="distinct"):
        ResourceScopes(read="papers:read", file_read="papers:read")


def test_the_file_arrives_with_its_checksum(session: Session) -> None:
    row = _row(session)

    content, checksum = _read(session, _declared(), row.id)

    assert content == BYTES
    assert checksum == hashlib.sha256(BYTES).hexdigest()


def test_the_read_scope_alone_fetches_nothing(session: Session) -> None:
    row = _row(session)
    with pytest.raises(ForbiddenError):
        _read(session, _declared(), row.id, _key("papers:read"))


def test_the_file_scope_alone_fetches_nothing(session: Session) -> None:
    row = _row(session)
    with pytest.raises(ForbiddenError):
        _read(session, _declared(), row.id, _key("papers:files"))


def test_another_companys_record_is_not_there(session: Session) -> None:
    row = _row(session)
    other = _key("papers:read", "papers:files", tenant=uuid.uuid4())
    with pytest.raises(ResourceGoneError):
        _read(session, _declared(), row.id, other)


def test_a_record_this_key_is_not_told_of_is_not_there(session: Session) -> None:
    row = _row(session)
    hidden = replace(_declared(), rows_for=lambda db, principal: sa.false())
    # the list now tells callers apart, so its key names an application
    with pytest.raises(ResourceGoneError):
        _read(session, hidden, row.id, replace(BOTH, named=True))


def test_a_removed_record_keeps_its_files_at_home(session: Session) -> None:
    row = _row(session, deleted=True)
    with pytest.raises(ResourceGoneError):
        _read(session, _declared(), row.id)


def test_a_file_taken_off_since_the_list_is_gone(session: Session) -> None:
    row = _row(session)
    with pytest.raises(ResourceGoneError):
        _read(session, _declared(files=()), row.id)


def test_a_record_that_is_no_id_is_gone(session: Session) -> None:
    with pytest.raises(ResourceGoneError):
        _read(session, _declared(), "not-an-id")


def test_changed_bytes_are_refused(session: Session) -> None:
    row = _row(session)
    with pytest.raises(ResourceUnavailableError):
        _read(session, _declared(stored=b"A made-up page"), row.id)


def test_a_file_beyond_the_largest_is_refused(session: Session) -> None:
    row = _row(session)
    huge = _named(size=MAX_SENT_FILE_BYTES + 1)
    with pytest.raises(FileTooLargeError):
        _read(session, _declared(files=(huge,)), row.id)
