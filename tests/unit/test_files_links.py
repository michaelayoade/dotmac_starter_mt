"""Which record uses which file, and the local-disk provider."""

from __future__ import annotations

import hashlib
import io
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from dotmac_files import (
    FileAlreadyLinked,
    FileInUse,
    FilePolicy,
    FileState,
    InvalidFileState,
    InvalidRecordRef,
    LocalDiskStorageProvider,
    NotTheUploader,
    ObjectMissing,
    PreparedFileConflict,
    StorageBoundaryViolation,
    StorageConflict,
    StoredFileNotFound,
    UploaderUnknown,
    attach_file,
    deletion_target,
    finalize_purge,
    list_file_links,
    prepare_upload,
    read_verified,
    record_presence,
    release_file_link,
    request_deletion,
    require_uploader,
    stage_file,
    verified_read_target,
)
from dotmac_files.links import records_with_content
from dotmac_files.models import (
    PlatformFileHold,
    PlatformFileLink,
    PlatformStoredFile,
    TenantFileHold,
    TenantFileLink,
    TenantStoredFile,
)
from dotmac_kernel.cache import PlatformScope, Scope, TenantScope
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

NOW = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
PDF = b"%PDF-1.7\nreceipt"
POLICY = FilePolicy(
    max_bytes=1024,
    allowed_extensions=frozenset({".pdf"}),
    allowed_media_types=frozenset({"application/pdf"}),
)
SCOPES = [TenantScope(uuid.uuid4()), PlatformScope()]


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_files": None}},
    )
    for model in (
        TenantStoredFile,
        PlatformStoredFile,
        TenantFileLink,
        PlatformFileLink,
        TenantFileHold,
        PlatformFileHold,
    ):
        model.__table__.create(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def _upload(
    db: Session, root: Path, scope: Scope, uploader: uuid.UUID | None = None
) -> uuid.UUID:
    prepared = prepare_upload(
        LocalDiskStorageProvider(root),
        scope=scope,
        policy=POLICY,
        original_filename="receipt.pdf",
        declared_media_type="application/pdf",
        chunks=[PDF],
        uploaded_by=uploader,
    )
    return stage_file(db, prepared=prepared).id


def _attach(db: Session, scope: Scope, file_id: uuid.UUID, record_id: uuid.UUID):
    return attach_file(
        db,
        scope=scope,
        file_id=file_id,
        record_type="expenses.receipt",
        record_id=record_id,
        now=NOW,
    )


def _release(db: Session, scope: Scope, file_id: uuid.UUID, record_id: uuid.UUID):
    return release_file_link(
        db,
        scope=scope,
        file_id=file_id,
        record_type="expenses.receipt",
        record_id=record_id,
        now=NOW,
    )


@pytest.mark.parametrize("scope", SCOPES, ids=["tenant", "platform"])
def test_attach_returns_the_stored_facts_and_lists_them(
    db: Session, tmp_path: Path, scope: Scope
) -> None:
    file_id, record = _upload(db, tmp_path, scope), uuid.uuid4()
    linked = _attach(db, scope, file_id, record)
    assert (linked.original_filename, linked.size_bytes, linked.media_type) == (
        "receipt.pdf",
        len(PDF),
        "application/pdf",
    )
    assert linked.checksum_sha256 == f"sha256:{hashlib.sha256(PDF).hexdigest()}"
    assert _attach(db, scope, file_id, record).link_id == linked.link_id
    listed = list_file_links(
        db, scope=scope, record_type="expenses.receipt", record_id=record
    )
    assert [item.link_id for item in listed] == [linked.link_id]


@pytest.mark.parametrize("scope", SCOPES, ids=["tenant", "platform"])
def test_a_used_file_is_refused_to_others_and_to_deletion(
    db: Session, tmp_path: Path, scope: Scope
) -> None:
    file_id, record = _upload(db, tmp_path, scope), uuid.uuid4()
    _attach(db, scope, file_id, record)
    with pytest.raises(FileAlreadyLinked):
        _attach(db, scope, file_id, uuid.uuid4())
    with pytest.raises(FileInUse):
        request_deletion(db, scope=scope, file_id=file_id, now=NOW)
    # Another record cannot end a link it does not hold.
    assert _release(db, scope, file_id, uuid.uuid4()) is None
    with pytest.raises(FileInUse):
        request_deletion(db, scope=scope, file_id=file_id, now=NOW)

    released = _release(db, scope, file_id, record)
    assert released is not None and released.released_at is not None
    assert not list_file_links(
        db, scope=scope, record_type="expenses.receipt", record_id=record
    )
    _attach(db, scope, file_id, uuid.uuid4())


@pytest.mark.parametrize("scope", SCOPES, ids=["tenant", "platform"])
def test_a_missing_or_deleting_file_cannot_be_attached(
    db: Session, tmp_path: Path, scope: Scope
) -> None:
    with pytest.raises(StoredFileNotFound):
        _attach(db, scope, uuid.uuid4(), uuid.uuid4())

    missing = _upload(db, tmp_path, scope)
    target = verified_read_target(db, scope=scope, file_ref=missing)
    assert (
        record_presence(db, target=target, exists=False, now=NOW) == FileState.MISSING
    )
    with pytest.raises(InvalidFileState):
        _attach(db, scope, missing, uuid.uuid4())

    pending = _upload(db, tmp_path, scope)
    request_deletion(db, scope=scope, file_id=pending, now=NOW)
    with pytest.raises(InvalidFileState):
        _attach(db, scope, pending, uuid.uuid4())
    finalize_purge(
        db, target=deletion_target(db, scope=scope, file_id=pending), now=NOW
    )
    with pytest.raises(InvalidFileState):
        _attach(db, scope, pending, uuid.uuid4())


@pytest.mark.parametrize("scope", SCOPES, ids=["tenant", "platform"])
def test_only_the_recorded_uploader_passes(
    db: Session, tmp_path: Path, scope: Scope
) -> None:
    person = uuid.uuid4()
    mine = _upload(db, tmp_path, scope, person)
    require_uploader(db, scope=scope, file_id=mine, person_id=person)
    with pytest.raises(NotTheUploader):
        require_uploader(db, scope=scope, file_id=mine, person_id=uuid.uuid4())
    with pytest.raises(UploaderUnknown):
        require_uploader(
            db, scope=scope, file_id=_upload(db, tmp_path, scope), person_id=person
        )
    with pytest.raises(StoredFileNotFound):
        require_uploader(db, scope=scope, file_id=uuid.uuid4(), person_id=person)


def test_another_scopes_file_is_not_found(db: Session, tmp_path: Path) -> None:
    file_id = _upload(db, tmp_path, TenantScope(uuid.uuid4()))
    for other in (TenantScope(uuid.uuid4()), PlatformScope()):
        with pytest.raises(StoredFileNotFound):
            _attach(db, other, file_id, uuid.uuid4())


@pytest.mark.parametrize("record_type", ["receipt", "Expenses.receipt", "a.b.c", ""])
def test_a_record_type_names_its_module(db: Session, record_type: str) -> None:
    with pytest.raises(InvalidRecordRef):
        list_file_links(
            db, scope=PlatformScope(), record_type=record_type, record_id=uuid.uuid4()
        )


def _put(provider: LocalDiskStorageProvider, key: str, payload: bytes) -> None:
    provider.put(
        key,
        io.BytesIO(payload),
        content_type="application/pdf",
        size_bytes=len(payload),
        checksum_sha256=f"sha256:{hashlib.sha256(payload).hexdigest()}",
    )


def test_local_disk_round_trips_through_the_verified_read(
    db: Session, tmp_path: Path
) -> None:
    scope = TenantScope(uuid.uuid4())
    file_id = _upload(db, tmp_path, scope)
    provider = LocalDiskStorageProvider(tmp_path)
    verified = read_verified(
        provider,
        scope=scope,
        target=verified_read_target(db, scope=scope, file_ref=file_id),
        limit=1024,
        allowed_media_types=frozenset({"application/pdf"}),
    )
    assert verified.content == PDF


def test_local_disk_keys_are_immutable_listed_and_deleted(tmp_path: Path) -> None:
    provider = LocalDiskStorageProvider(tmp_path)
    _put(provider, "platform/files/a", PDF)
    _put(provider, "platform/files/a", PDF)  # identical replay
    with pytest.raises(StorageConflict):
        _put(provider, "platform/files/a", PDF + b"x")
    assert provider.open("platform/files/a").read() == PDF
    assert [i.key for i in provider.list("platform/files/")] == ["platform/files/a"]
    assert not list(provider.list("tenants/"))
    provider.delete("platform/files/a")
    provider.delete("platform/files/a")
    assert not provider.exists("platform/files/a")
    with pytest.raises(ObjectMissing):
        provider.open("platform/files/a")


def test_local_disk_refuses_wrong_bytes_and_leaves_nothing(tmp_path: Path) -> None:
    provider = LocalDiskStorageProvider(tmp_path)
    with pytest.raises(StorageConflict):
        provider.put(
            "platform/files/a",
            io.BytesIO(PDF),
            content_type="application/pdf",
            size_bytes=len(PDF),
            checksum_sha256=f"sha256:{'0' * 64}",
        )
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


@pytest.mark.parametrize(
    "key", ["../escape", "/etc/passwd", "a/../../b", "a//b", "a/.", "", "linked/x"]
)
def test_local_disk_keys_never_leave_the_root(tmp_path: Path, key: str) -> None:
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "x").write_bytes(PDF)
    (root / "linked").symlink_to(outside)
    provider = LocalDiskStorageProvider(root)
    for call in (provider.open, provider.exists, provider.delete):
        with pytest.raises(StorageBoundaryViolation):
            call(key)
    with pytest.raises(StorageBoundaryViolation):
        _put(provider, key, PDF)
    assert (outside / "x").read_bytes() == PDF


def test_local_disk_needs_an_absolute_root() -> None:
    with pytest.raises(ValueError, match="absolute"):
        LocalDiskStorageProvider("relative/dir")


def test_an_identity_cannot_be_replayed_with_another_uploader(
    db: Session, tmp_path: Path
) -> None:
    prepared = prepare_upload(
        LocalDiskStorageProvider(tmp_path),
        scope=PlatformScope(),
        policy=POLICY,
        original_filename="receipt.pdf",
        declared_media_type="application/pdf",
        chunks=[PDF],
        uploaded_by=uuid.uuid4(),
    )
    stage_file(db, prepared=prepared)
    with pytest.raises(PreparedFileConflict, match="uploaded_by"):
        stage_file(db, prepared=replace(prepared, uploaded_by=uuid.uuid4()))


def test_which_records_of_a_kind_hold_a_content_now(
    db: Session, tmp_path: Path
) -> None:
    scope = SCOPES[0]
    assert isinstance(scope, TenantScope)
    record = uuid.uuid4()
    file_id = _upload(db, tmp_path, scope)
    _attach(db, scope, file_id, record)
    content = f"sha256:{hashlib.sha256(PDF).hexdigest()}"

    def holding(kind: str = "expenses.receipt", checksum: str = content) -> set:
        return records_with_content(
            db, tenant_id=scope.tenant_id, record_type=kind, checksum_sha256=checksum
        )

    assert holding() == {record}
    assert holding(kind="expenses.other") == set()
    assert holding(checksum="sha256:" + "0" * 64) == set()
    _release(db, scope, file_id, record)
    assert holding() == set()
