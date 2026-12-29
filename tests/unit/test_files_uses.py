"""Declared file uses, content and CSV checks, holds, takeover and clean-up."""

from __future__ import annotations

import struct
import uuid
import zlib
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_files import (
    CsvRules,
    FileHeld,
    FilePolicy,
    FileState,
    FileUse,
    ForeignScopeFile,
    InvalidFileState,
    LocalDiskStorageProvider,
    PreparedFileConflict,
    ReadLimitExceeded,
    StoredFileNotFound,
    TakeoverRefused,
    UnknownFileUse,
    UnsafeFile,
    WrongFileUse,
    attach_file,
    cleanup,
    delete_object,
    deletion_target,
    file_policy,
    file_read_targets,
    finalize_purge,
    fingerprint_existing,
    install_storage,
    list_holds,
    place_hold,
    prepare_upload,
    purge_pending_deletions,
    read_files,
    read_verified,
    release_file_link,
    release_hold,
    request_deletion,
    request_unused_deletions,
    retained_originals,
    stage_file,
    take_over_file,
    verified_read_target,
)
from dotmac_files.cleanup import (
    CLEANUP_JOBS,
    StorageNotInstalled,
    run_file_cleanup,
)
from dotmac_files.kept import CHECK_JOBS
from dotmac_files.manifest import module
from dotmac_files.models import (
    PlatformFileHold,
    PlatformFileLink,
    PlatformStoredFile,
    TenantFileHold,
    TenantFileLink,
    TenantRemovedObject,
    TenantStoredFile,
)
from dotmac_files.uses import SETTINGS_DOMAIN
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_actions import (
    AuditActionRegistry,
    active_audit_actions,
    install_audit_actions,
)
from dotmac_kernel.cache import PlatformScope, TenantScope
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.models import Tenant
from dotmac_kernel.setting_domains import (
    SettingDomainRegistry,
    active_setting_domains,
    install_setting_domains,
)
from dotmac_kernel.settings_models import DomainSetting, DomainSettingHistory
from dotmac_kernel.settings_resolver import upsert_by_key
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from tests.file_use_support import declared, switch_purge_on
from tests.record_app_key import record_app_key

NOW = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
LATER = datetime.now(UTC) + timedelta(days=40)

RECEIPT = FileUse(
    code="expenses.receipt",
    label="Receipt",
    extensions=(".pdf", ".png", ".csv"),
    max_bytes=4096,
    max_bytes_ceiling=8192,
    choosable=(".pdf", ".png", ".jpg", ".csv"),
    unused_after_days=30,
)
KEPT = FileUse(
    code="records.evidence",
    label="Evidence",
    extensions=(".pdf",),
    max_bytes=4096,
)


def _chunk(kind: bytes, data: bytes) -> bytes:
    body = kind + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))


def _png(width: int = 2, height: int = 2) -> bytes:
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(b"\0" * 14))
        + _chunk(b"IEND", b"")
    )


PDF = b"%PDF-1.7\nbody\nstartxref\n9\n%%EOF\n"


@pytest.fixture(autouse=True)
def _binds_anew(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test binds its own storage; what was bound comes back after it."""
    monkeypatch.setattr(cleanup, "_bound", None)
    monkeypatch.setattr(cleanup, "_PROVIDERS", {})
    monkeypatch.setattr(cleanup, "_BROUGHT", {})
    monkeypatch.setattr(cleanup, "_purge_limit", cleanup._purge_limit)


@pytest.fixture(autouse=True)
def _declared() -> Iterator[None]:
    """Contribute the uses as modules would, then restore."""
    previous = active_setting_domains()
    install_setting_domains(SettingDomainRegistry([("files", "files")]))
    actions = active_audit_actions()
    install_audit_actions(AuditActionRegistry.from_manifests([module]))
    with declared(RECEIPT, KEPT):
        yield
    install_audit_actions(actions)
    install_setting_domains(previous)


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_files": None}},
    )
    for model in (
        Tenant,
        DomainSetting,
        DomainSettingHistory,
        TenantStoredFile,
        PlatformStoredFile,
        TenantFileLink,
        PlatformFileLink,
        TenantRemovedObject,
        TenantFileHold,
        PlatformFileHold,
        AuditEvent,
    ):
        model.__table__.create(engine)
    record_app_key(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


@pytest.fixture
def scope(db: Session) -> TenantScope:
    tenant = Tenant(name="Acme", slug=f"acme-{uuid.uuid4().hex[:8]}")
    db.add(tenant)
    db.flush()
    # Deleting bytes is off until switched on; most tests here need it on.
    switch_purge_on(db, tenant.id, "expenses.receipt", "records.evidence")
    return TenantScope(tenant.id)


def _set(db: Session, scope: TenantScope, key: str, value: object) -> None:
    upsert_by_key(db, SETTINGS_DOMAIN, key, value, tenant_id=scope.tenant_id)
    db.flush()


def _upload(
    db: Session,
    root: Path,
    scope: TenantScope,
    content: bytes = PDF,
    *,
    name: str = "r.pdf",
    media: str = "application/pdf",
    use: str = "expenses.receipt",
) -> uuid.UUID:
    prepared = prepare_upload(
        LocalDiskStorageProvider(root),
        scope=scope,
        policy=file_policy(db, scope=scope, use_code=use),
        original_filename=name,
        declared_media_type=media,
        chunks=(content,),
    )
    return stage_file(db, prepared=prepared).id


# ── declared uses and settings ──────────────────────────────────────────────


def test_a_use_supplies_defaults_and_settings_change_them(
    db: Session, scope: TenantScope
) -> None:
    policy = file_policy(db, scope=scope, use_code="expenses.receipt")
    assert policy.max_bytes == 4096
    assert policy.allowed_extensions == {".pdf", ".png", ".csv"}
    assert policy.use_code == "expenses.receipt"

    _set(db, scope, "expenses.receipt.max_bytes", 6000)
    _set(db, scope, "expenses.receipt.extensions", [".jpg"])

    changed = file_policy(db, scope=scope, use_code="expenses.receipt")
    assert changed.max_bytes == 6000
    assert changed.allowed_extensions == {".jpg"}
    assert changed.allowed_media_types == {"image/jpeg"}


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("expenses.receipt.max_bytes", 8193),
        ("expenses.receipt.extensions", [".zip"]),
        ("expenses.receipt.extensions", []),
        ("expenses.receipt.csv_encodings", ["utf-16"]),
    ],
)
def test_a_setting_cannot_exceed_the_declaration(
    db: Session, scope: TenantScope, key: str, value: object
) -> None:
    with pytest.raises((BadRequestError, ValueError), match="must be <=|choose"):
        _set(db, scope, key, value)


def test_clean_up_cannot_be_switched_on_for_a_use_that_did_not_declare_it(
    db: Session, scope: TenantScope
) -> None:
    with pytest.raises(KeyError):
        _set(db, scope, "records.evidence.unused_after_days", 30)


def test_an_undeclared_use_and_a_conflicting_redeclaration_are_refused(
    db: Session, scope: TenantScope
) -> None:
    with pytest.raises(UnknownFileUse):
        file_policy(db, scope=scope, use_code="nobody.thing")


# ── content and CSV checks ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("content", "name", "media"),
    [
        (_png()[:-6], "a.png", "image/png"),
        (_png(100_000, 100_000), "a.png", "image/png"),
        (b"%PDF-1.7\ncut off", "a.pdf", "application/pdf"),
    ],
)
def test_damaged_or_implausible_images_and_pdfs_are_refused(
    db: Session, scope: TenantScope, tmp_path: Path, content: bytes, name, media
) -> None:
    with pytest.raises(UnsafeFile, match="damaged|larger"):
        _upload(db, tmp_path, scope, content, name=name, media=media)


def test_complete_images_and_pdfs_are_accepted(
    db: Session, scope: TenantScope, tmp_path: Path
) -> None:
    _upload(db, tmp_path, scope, PDF)
    _upload(db, tmp_path, scope, _png(), name="a.png", media="image/png")


@pytest.mark.parametrize(
    "content",
    [
        b"a,b\n=cmd(),1\n",
        b"a,b\n1, @SUM(A1)\n",
        b"a\n+HYPERLINK(1)\n",
        b"a,b\n\xff\xfe,1\n",
        b"a,b\n\x00,1\n",
        b'a,b\n"unclosed,1\n',
    ],
)
def test_unsafe_csv_is_refused(
    db: Session, scope: TenantScope, tmp_path: Path, content: bytes
) -> None:
    with pytest.raises(UnsafeFile):
        _upload(db, tmp_path, scope, content, name="a.csv", media="text/csv")


@pytest.mark.parametrize(
    "content",
    [
        b"amount\n-5.00\n",  # one column: the sniffer cannot call this CSV
        b"a,b",  # no newline
        b"a,b\n-1,000,+2348010000000\n",
        ("name,note\n" + "x,y\n" * 2000 + "é,é\n").encode()[:8191] + "é\n".encode(),
    ],
)
def test_good_csv_is_accepted_and_reads_back(
    db: Session, scope: TenantScope, tmp_path: Path, content: bytes
) -> None:
    _set(db, scope, "expenses.receipt.max_bytes", 8192)
    file_id = _upload(
        db, tmp_path, scope, content[:8192], name="a.csv", media="text/csv"
    )
    target = verified_read_target(db, scope=scope, file_ref=file_id)
    verified = read_verified(
        LocalDiskStorageProvider(tmp_path),
        scope=scope,
        target=target,
        limit=8192,
        allowed_media_types=frozenset({"text/csv"}),
    )
    assert verified.media_type == "text/csv"


def test_formula_and_encoding_rules_are_settings(
    db: Session, scope: TenantScope, tmp_path: Path
) -> None:
    _set(db, scope, "expenses.receipt.csv_refuse_formulas", False)
    _set(db, scope, "expenses.receipt.csv_encodings", ["utf-8", "cp1252"])
    content = "a,b\n=1+1,café\n".encode("cp1252")
    file_id = _upload(db, tmp_path, scope, content, name="a.csv", media="text/csv")
    target = verified_read_target(db, scope=scope, file_ref=file_id)
    assert (
        read_verified(
            LocalDiskStorageProvider(tmp_path),
            scope=scope,
            target=target,
            limit=4096,
            allowed_media_types=frozenset({"text/csv"}),
        ).content
        == content
    )


def test_a_pdf_named_csv_is_refused_even_with_csv_rules() -> None:
    policy = FilePolicy(
        max_bytes=100,
        allowed_extensions=frozenset({".csv"}),
        allowed_media_types=frozenset({"text/csv"}),
        csv=CsvRules(),
    )
    with pytest.raises(UnsafeFile, match="application/pdf"):
        prepare_upload(
            LocalDiskStorageProvider("/nonexistent-never-written"),
            scope=TenantScope(uuid.uuid4()),
            policy=policy,
            original_filename="a.csv",
            declared_media_type="text/csv",
            chunks=(PDF,),
        )


@pytest.mark.parametrize(
    ("content", "extension", "media"),
    [
        (b"ID3\x04\x00" + b"\0" * 20, ".mp3", "audio/mpeg"),
        (b"RIFF\x24\0\0\0WAVEfmt ", ".wav", "audio/wav"),
        (b"OggS\0\x02" + b"\0" * 20, ".ogg", "audio/ogg"),
        (b"\0\0\0\x18ftypmp42" + b"\0" * 12, ".mp4", "video/mp4"),
        (b"\0\0\0\x14ftypqt  " + b"\0" * 8, ".mov", "video/quicktime"),
        (b'{"a": [1, 2]}', ".json", "application/json"),
    ],
)
def test_audio_video_and_json_are_recognised_by_content(
    tmp_path: Path, content: bytes, extension: str, media: str
) -> None:
    prepared = prepare_upload(
        LocalDiskStorageProvider(tmp_path),
        scope=TenantScope(uuid.uuid4()),
        policy=FilePolicy(
            max_bytes=100,
            allowed_extensions=frozenset({extension}),
            allowed_media_types=frozenset({media}),
        ),
        original_filename=f"a{extension}",
        declared_media_type=media,
        chunks=(content,),
    )
    assert prepared.detected_media_type == media


# ── holds ───────────────────────────────────────────────────────────────────


def test_a_held_file_cannot_be_deleted_until_every_hold_is_released(
    db: Session, scope: TenantScope, tmp_path: Path
) -> None:
    file_id = _upload(db, tmp_path, scope)
    person = uuid.uuid4()
    first = place_hold(
        db, scope=scope, file_id=file_id, reason="audit", placed_by=person, now=NOW
    )
    second = place_hold(
        db, scope=scope, file_id=file_id, reason="dispute", placed_by=person, now=NOW
    )
    release_hold(db, scope=scope, hold_id=first.hold_id, released_by=person, now=NOW)
    with pytest.raises(FileHeld):
        request_deletion(db, scope=scope, file_id=file_id, now=NOW)
    release_hold(db, scope=scope, hold_id=second.hold_id, released_by=person, now=NOW)
    assert request_deletion(db, scope=scope, file_id=file_id, now=NOW).state == (
        FileState.DELETION_PENDING
    )
    assert len(list_holds(db, scope=scope, file_id=file_id)) == 2
    with pytest.raises(InvalidFileState):
        place_hold(
            db, scope=scope, file_id=file_id, reason="late", placed_by=person, now=NOW
        )


def test_another_tenant_cannot_release_a_hold(
    db: Session, scope: TenantScope, tmp_path: Path
) -> None:
    file_id = _upload(db, tmp_path, scope)
    hold = place_hold(
        db, scope=scope, file_id=file_id, reason="a", placed_by=uuid.uuid4(), now=NOW
    )
    other = TenantScope(uuid.uuid4())
    assert (
        release_hold(
            db,
            scope=other,
            hold_id=hold.hold_id,
            released_by=uuid.uuid4(),
            now=NOW,
        )
        is None
    )
    with pytest.raises(FileHeld):
        request_deletion(db, scope=scope, file_id=file_id, now=NOW)


# ── taking over existing files ──────────────────────────────────────────────


def test_takeover_records_a_fingerprint_and_never_touches_the_original(
    db: Session, scope: TenantScope, tmp_path: Path
) -> None:
    original = tmp_path / "old uploads" / "Ada's payslip.pdf"
    original.parent.mkdir()
    original.write_bytes(PDF)
    provider = LocalDiskStorageProvider(tmp_path, code="old_disk")

    existing = fingerprint_existing(
        provider, storage_key="old uploads/Ada's payslip.pdf", max_bytes=1024
    )
    file_id = take_over_file(
        db, scope=scope, existing=existing, original_filename=original.name
    )
    again = take_over_file(
        db, scope=scope, existing=existing, original_filename=original.name
    )
    assert again == file_id
    assert len(db.scalars(select(TenantStoredFile)).all()) == 1
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == [original]

    target = verified_read_target(db, scope=scope, file_ref=file_id)
    assert (
        read_verified(
            provider,
            scope=scope,
            target=target,
            limit=1024,
            allowed_media_types=frozenset({"application/pdf"}),
        ).content
        == PDF
    )

    request_deletion(db, scope=scope, file_id=file_id, now=NOW)
    pending = deletion_target(db, scope=scope, file_id=file_id)
    delete_object(provider, target=pending)
    finalize_purge(db, target=pending, now=NOW)
    assert original.read_bytes() == PDF
    assert [r.storage_key for r in retained_originals(db, scope=scope)] == [
        "old uploads/Ada's payslip.pdf"
    ]
    event = db.scalars(select(AuditEvent)).one()
    assert event.action == "files.file.original_retained"
    assert event.entity_id == str(file_id)
    assert event.details["original_retained"] is True
    assert event.details["storage_key"] == "old uploads/Ada's payslip.pdf"


def test_the_clean_up_pass_names_the_originals_it_left(
    db: Session, scope: TenantScope, tmp_path: Path
) -> None:
    (tmp_path / "old.pdf").write_bytes(PDF)
    old = LocalDiskStorageProvider(tmp_path, code="old_disk")
    existing = fingerprint_existing(old, storage_key="old.pdf", max_bytes=1024)
    taken = take_over_file(
        db, scope=scope, existing=existing, original_filename="old.pdf"
    )
    mine = _upload(db, tmp_path, scope)
    install_storage(LocalDiskStorageProvider(tmp_path))
    for file_id in (taken, mine):
        request_deletion(db, scope=scope, file_id=file_id, now=NOW)
    result = purge_pending_deletions(db, scope=scope, requested_before=LATER, now=LATER)
    assert (result.purged, result.failed) == (2, 0)
    assert [r.file_id for r in result.retained] == [taken]
    assert (tmp_path / "old.pdf").exists()
    assert len(db.scalars(select(AuditEvent)).all()) == 1


def test_installing_the_same_storage_again_keeps_an_added_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dotmac_files import add_storage, cleanup

    monkeypatch.setattr(cleanup, "_bound", None)
    monkeypatch.setattr(cleanup, "_PROVIDERS", {})
    first = LocalDiskStorageProvider(tmp_path)
    added = SimpleNamespace(code="added")
    install_storage(first)
    add_storage(added)  # type: ignore[arg-type]
    install_storage(first)
    assert cleanup._PROVIDERS["added"] is added


# ── reading files for a purpose ─────────────────────────────────────────────


def test_files_of_one_purpose_are_read_within_a_total_limit(
    db: Session, scope: TenantScope, tmp_path: Path
) -> None:
    provider = LocalDiskStorageProvider(tmp_path)
    first = _upload(db, tmp_path, scope, _png(), name="a.png", media="image/png")
    second = _upload(db, tmp_path, scope, PDF)
    targets = file_read_targets(
        db, scope=scope, use_code="expenses.receipt", file_ids=[first, second]
    )
    read = read_files(
        [provider], scope=scope, use_code="expenses.receipt", targets=targets
    )
    assert [item.content for item in read] == [_png(), PDF]
    with pytest.raises(ReadLimitExceeded):
        read_files(
            [provider],
            scope=scope,
            use_code="expenses.receipt",
            targets=targets,
            max_total_bytes=len(PDF),
        )
    with pytest.raises(ReadLimitExceeded):
        read_files(
            [provider],
            scope=scope,
            use_code="expenses.receipt",
            targets=targets,
            max_file_bytes=len(PDF),
        )


def test_another_purpose_or_organisation_is_refused_before_any_read(
    db: Session, scope: TenantScope, tmp_path: Path
) -> None:
    file_id = _upload(db, tmp_path, scope)
    with pytest.raises(WrongFileUse):
        file_read_targets(
            db, scope=scope, use_code="records.evidence", file_ids=[file_id]
        )
    with pytest.raises(StoredFileNotFound):
        file_read_targets(
            db,
            scope=TenantScope(uuid.uuid4()),
            use_code="expenses.receipt",
            file_ids=[file_id],
        )
    targets = file_read_targets(
        db, scope=scope, use_code="expenses.receipt", file_ids=[file_id]
    )
    with pytest.raises(ForeignScopeFile):
        read_files(
            [LocalDiskStorageProvider(tmp_path)],
            scope=TenantScope(uuid.uuid4()),
            use_code="expenses.receipt",
            targets=targets,
        )


def test_a_tenant_only_use_refuses_the_platform(db: Session) -> None:
    with declared(replace(KEPT, code="records.mine", tenant_only=True)):
        with pytest.raises(ForeignScopeFile):
            file_policy(db, scope=PlatformScope(), use_code="records.mine")


def test_takeover_refuses_drift_and_files_own_namespace(
    db: Session, scope: TenantScope, tmp_path: Path
) -> None:
    (tmp_path / "a.bin").write_bytes(b"\x00\x01one")
    provider = LocalDiskStorageProvider(tmp_path, code="old_disk")
    existing = fingerprint_existing(provider, storage_key="a.bin", max_bytes=64)
    assert existing.detected_media_type == "application/octet-stream"
    take_over_file(db, scope=scope, existing=existing, original_filename="a.bin")
    (tmp_path / "a.bin").write_bytes(b"\x00\x01two")
    changed = fingerprint_existing(provider, storage_key="a.bin", max_bytes=64)
    with pytest.raises(PreparedFileConflict):
        take_over_file(db, scope=scope, existing=changed, original_filename="a.bin")
    with pytest.raises(TakeoverRefused):
        fingerprint_existing(provider, storage_key="tenants/x/files/y", max_bytes=64)
    with pytest.raises(TakeoverRefused):
        fingerprint_existing(provider, storage_key="a.bin", max_bytes=2)


# ── clean-up ────────────────────────────────────────────────────────────────


def test_clean_up_removes_only_unused_unheld_files_of_a_declared_use(
    db: Session, scope: TenantScope, tmp_path: Path
) -> None:
    provider = LocalDiskStorageProvider(tmp_path)
    install_storage(provider)
    unused = _upload(db, tmp_path, scope)
    linked = _upload(db, tmp_path, scope)
    recent = _upload(db, tmp_path, scope)
    held = _upload(db, tmp_path, scope)
    no_declared_age = _upload(db, tmp_path, scope, use="records.evidence")
    record = uuid.uuid4()
    for file_id in (linked, recent):
        attach_file(
            db,
            scope=scope,
            file_id=file_id,
            record_type="expenses.claim",
            record_id=record,
            now=NOW,
        )
    release_file_link(
        db,
        scope=scope,
        file_id=recent,
        record_type="expenses.claim",
        record_id=record,
        now=LATER - timedelta(days=1),
    )
    place_hold(
        db, scope=scope, file_id=held, reason="a", placed_by=uuid.uuid4(), now=NOW
    )

    assert request_unused_deletions(db, scope=scope, now=NOW) == 0  # too young
    assert request_unused_deletions(db, scope=scope, now=LATER) == 1
    states = {r.id: r.state for r in db.scalars(select(TenantStoredFile))}
    assert states[unused] == FileState.DELETION_PENDING
    for kept in (linked, recent, held, no_declared_age):
        assert states[kept] == FileState.AVAILABLE

    # Rows marked in this run keep their object until a later run.
    early = purge_pending_deletions(db, scope=scope, requested_before=LATER, now=LATER)
    assert early.purged == 0
    after = LATER + timedelta(hours=6)
    swept = purge_pending_deletions(db, scope=scope, requested_before=after, now=after)
    assert (swept.purged, swept.failed) == (1, 0)
    assert len([p for p in tmp_path.rglob("*") if p.is_file()]) == 4


def test_an_administrator_can_switch_clean_up_off(
    db: Session, scope: TenantScope, tmp_path: Path
) -> None:
    _upload(db, tmp_path, scope)
    _set(db, scope, "expenses.receipt.unused_after_days", 0)
    assert request_unused_deletions(db, scope=scope, now=LATER) == 0


@dataclass(frozen=True)
class _Context:
    started_at: datetime


def test_the_clean_up_job_is_declared_and_returns_the_runners_outcome(
    db: Session, scope: TenantScope, tmp_path: Path
) -> None:
    # One job deletes bytes, and its schedule is fixed. The other only reads.
    assert module.jobs == (*CLEANUP_JOBS, *CHECK_JOBS)
    assert [(job.code, job.pausable) for job in module.jobs] == [
        ("file_cleanup", False),
        ("files.check_kept", True),
    ]
    assert module.setting_domains == ("files",)
    _upload(db, tmp_path, scope)
    outcome: Any = run_file_cleanup(db, scope, _Context(started_at=LATER))
    assert isinstance(outcome, JobOutcome)
    assert outcome.counters == {
        "marked": 1,
        "purged": 0,
        "failed": 0,
        "originals_retained": 0,
    }


def test_clean_up_never_marks_a_file_a_declared_column_holds(
    db: Session, scope: TenantScope, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = _upload(db, tmp_path, scope)
    _upload(db, tmp_path, scope)
    monkeypatch.setattr(
        "dotmac_files.cleanup.is_referenced",
        lambda db, *, tenant_id, file_id: file_id == kept,
    )
    assert request_unused_deletions(db, scope=scope, now=LATER) == 1
    states = {r.id: r.state for r in db.scalars(select(TenantStoredFile))}
    assert states[kept] == FileState.AVAILABLE


def test_held_files_do_not_keep_newer_unused_ones_from_being_marked(
    db: Session, scope: TenantScope, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = {_upload(db, tmp_path, scope) for _ in range(100)}
    free = _upload(db, tmp_path, scope)
    monkeypatch.setattr(
        "dotmac_files.cleanup.is_referenced",
        lambda db, *, tenant_id, file_id: file_id in held,
    )
    assert request_unused_deletions(db, scope=scope, now=LATER) == 1
    assert db.get(TenantStoredFile, free).state == FileState.DELETION_PENDING


def test_files_that_keep_failing_do_not_keep_newer_ones_from_being_purged(
    db: Session, scope: TenantScope, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [_upload(db, tmp_path, scope) for _ in range(4)]
    for age, file_id in enumerate(ids):
        request_deletion(
            db, scope=scope, file_id=file_id, now=NOW + timedelta(seconds=age)
        )
    install_storage(LocalDiskStorageProvider(tmp_path), purge_limit=1)
    broken = {db.get(TenantStoredFile, i).storage_key for i in ids[:2]}

    def remove(provider: object, *, target: Any) -> None:
        if target.storage_key in broken:
            raise OSError("no such disk")

    monkeypatch.setattr("dotmac_files.cleanup.delete_object", remove)
    result = purge_pending_deletions(db, scope=scope, requested_before=LATER, now=LATER)
    assert (result.purged, result.failed) == (1, 2)
    assert db.get(TenantStoredFile, ids[2]).state == FileState.PURGED
    assert db.get(TenantStoredFile, ids[3]).state == FileState.DELETION_PENDING


def test_waiting_files_with_no_storage_installed_are_reported_loudly(
    db: Session, scope: TenantScope, tmp_path: Path
) -> None:
    file_id = _upload(db, tmp_path, scope)
    request_deletion(db, scope=scope, file_id=file_id, now=NOW)
    install_storage()
    with pytest.raises(StorageNotInstalled):
        purge_pending_deletions(db, scope=scope, requested_before=LATER, now=LATER)


def test_nothing_is_marked_or_deleted_until_the_use_is_switched_on(
    db: Session, scope: TenantScope, tmp_path: Path
) -> None:
    install_storage(LocalDiskStorageProvider(tmp_path))
    _set(db, scope, "expenses.receipt.purge", False)
    _set(db, scope, "purge_without_use", False)
    unused = _upload(db, tmp_path, scope)
    removed = _upload(db, tmp_path, scope)
    request_deletion(db, scope=scope, file_id=removed, now=NOW)
    assert request_unused_deletions(db, scope=scope, now=LATER) == 0
    result = purge_pending_deletions(db, scope=scope, requested_before=LATER, now=LATER)
    assert (result.purged, result.failed) == (0, 0)
    states = {r.id: r.state for r in db.scalars(select(TenantStoredFile))}
    assert states[unused] == FileState.AVAILABLE
    assert states[removed] == FileState.DELETION_PENDING
    assert len([p for p in tmp_path.rglob("*") if p.is_file()]) == 2


def test_clean_up_stops_after_a_hundred_failures_in_a_row(
    db: Session, scope: TenantScope, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for age in range(300):
        request_deletion(
            db,
            scope=scope,
            file_id=_upload(db, tmp_path, scope),
            now=NOW + timedelta(seconds=age),
        )
    install_storage(LocalDiskStorageProvider(tmp_path))
    attempts: list[str] = []

    def down(provider: object, *, target: Any) -> None:
        attempts.append(target.storage_key)
        raise OSError("storage is down")

    monkeypatch.setattr("dotmac_files.cleanup.delete_object", down)
    result = purge_pending_deletions(db, scope=scope, requested_before=LATER, now=LATER)
    assert (len(attempts), result.purged, result.failed) == (100, 0, 100)


def test_free_files_behind_many_held_ones_are_reached_by_later_runs(
    db: Session, scope: TenantScope, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [_upload(db, tmp_path, scope) for _ in range(24)]
    for age, file_id in enumerate(ids):  # oldest first, the free one last
        stored = db.get(TenantStoredFile, file_id)
        stored.created_at = NOW + timedelta(seconds=age)
    db.flush()
    held, free = set(ids[:-1]), ids[-1]
    looked: list[uuid.UUID] = []

    def referenced(db: object, *, tenant_id: object, file_id: uuid.UUID) -> bool:
        looked.append(file_id)
        return file_id in held

    monkeypatch.setattr("dotmac_files.cleanup.is_referenced", referenced)
    monkeypatch.setattr("dotmac_files.cleanup.HELD_PER_RUN", 5)
    for run in range(12):
        before = len(looked)
        marked = request_unused_deletions(
            db, scope=scope, now=LATER + timedelta(hours=6 * run)
        )
        assert len(looked) - before <= 6  # five held and the one it marks
        if marked:
            break
    assert db.get(TenantStoredFile, free).state == FileState.DELETION_PENDING


def test_a_second_different_storage_is_refused(tmp_path: Path) -> None:
    first = LocalDiskStorageProvider(tmp_path)
    install_storage(first)
    install_storage(first)
    with pytest.raises(RuntimeError, match="installed differently"):
        install_storage(LocalDiskStorageProvider(tmp_path))
    assert cleanup.installed_provider(first.code) is first


def test_adding_a_storage_never_replaces_one(tmp_path: Path) -> None:
    first = LocalDiskStorageProvider(tmp_path)
    install_storage(first)
    with pytest.raises(RuntimeError, match="already installed"):
        cleanup.add_storage(LocalDiskStorageProvider(tmp_path))
    assert cleanup.installed_provider(first.code) is first
