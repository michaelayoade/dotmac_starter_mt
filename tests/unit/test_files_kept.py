"""Stored files that are no longer in the storage (E76, D-1385, D-1670).
Written new, not run."""

from __future__ import annotations

import io
from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_files import (
    FilePolicy,
    LocalDiskStorageProvider,
    attach_file,
    cleanup,
    health,
    kept,
    local_disk,
    prepare_upload,
    restored,
    stage_file,
    web,
)
from dotmac_files.contracts import FileState, Found
from dotmac_files.health import _right_storage
from dotmac_files.kept import NONE_THERE, UNANSWERED, Round, storage_is_right
from dotmac_files.lists import _say_lost, _try_again
from dotmac_files.models import (
    TenantFileHold,
    TenantFileLink,
    TenantRemovedObject,
    TenantStorageCheck,
    TenantStoredFile,
)
from dotmac_files.own import STAFF_FILES
from dotmac_files.physical import examine_object
from dotmac_files.providers import StorageUnavailable
from dotmac_files.restored import put_back
from dotmac_files.service import reconciliation_target, record_check, record_presence
from dotmac_kernel.app_health import NOT_WORKING, UNKNOWN, WORKING, HealthContext
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.setting_domains import (
    SettingDomainRegistry,
    active_setting_domains,
    install_setting_domains,
)
from dotmac_kernel.settings_models import DomainSetting, DomainSettingHistory
from sqlalchemy import create_engine, true
from sqlalchemy.orm import Session

PDF = b"%PDF-1.7\nbody\nstartxref\n9\n%%EOF\n"
RECORD = "payables.contractor_invoice"
MODELS = (
    TenantStoredFile,
    TenantFileLink,
    TenantFileHold,
    TenantStorageCheck,
    TenantRemovedObject,
    DomainSetting,
    DomainSettingHistory,
    AuditEvent,
    Tenant,
    Party,
)


@pytest.fixture(autouse=True)
def _domains() -> Iterator[None]:
    previous = active_setting_domains()
    install_setting_domains(SettingDomainRegistry([("files", "files")]))
    yield
    install_setting_domains(previous)


@pytest.fixture(autouse=True)
def _binds_anew(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cleanup, "_bound", None)
    monkeypatch.setattr(cleanup, "_PROVIDERS", {})
    monkeypatch.setattr(cleanup, "_BROUGHT", {})


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_files": None}},
    )
    for model in MODELS:
        model.__table__.create(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


@pytest.fixture
def scope() -> TenantScope:
    return TenantScope(uuid4())


@pytest.fixture
def disk(tmp_path) -> LocalDiskStorageProvider:
    provider = LocalDiskStorageProvider(tmp_path.resolve())
    cleanup.install_storage(provider)
    return provider


def _file(
    db: Session,
    scope: TenantScope,
    disk: LocalDiskStorageProvider,
    record: UUID,
    content: bytes = PDF,
) -> TenantStoredFile:
    prepared = prepare_upload(
        disk,
        scope=scope,
        policy=FilePolicy(
            max_bytes=4096,
            allowed_extensions=frozenset({".pdf"}),
            allowed_media_types=frozenset({"application/pdf"}),
            use_code=STAFF_FILES.use.code,
        ),
        original_filename="invoice.pdf",
        declared_media_type="application/pdf",
        chunks=(content,),
    )
    stored = stage_file(db, prepared=prepared)
    attach_file(
        db,
        scope=scope,
        file_id=stored.id,
        record_type=RECORD,
        record_id=record,
        now=datetime.now(UTC),
    )
    return stored


def test_a_missing_file_stays_named_to_the_other_application_without_bytes(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider
) -> None:
    record = uuid4()
    stored = _file(db, scope, disk, record)
    stored.state = str(FileState.MISSING)
    db.flush()

    named = web._sendable(db, scope.tenant_id, RECORD, record)

    assert [one[0] for one in named] == [stored.id]
    assert web._sent_read(db, scope.tenant_id, RECORD, record, stored.id) is None


def test_a_missing_file_is_said_in_words_and_an_outsider_hears_no_storage(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider
) -> None:
    record = uuid4()
    stored = _file(db, scope, disk, record)
    stored.state = str(FileState.MISSING)
    db.flush()

    def answer(staff: bool) -> tuple[int, bytes]:
        found = web._hand_over(
            db,
            scope,
            RECORD,
            record,
            stored.id,
            person_id=None,
            party_id=None,
            staff=staff,
        )
        return found.status_code, found.body

    assert answer(True) == (409, web.NOT_IN_STORAGE.encode())
    assert answer(False) == (409, web.NOT_AVAILABLE_NOW.encode())
    assert io.BytesIO(answer(False)[1]).read().count(b"storage") == 0


def _examine(
    db: Session,
    scope: TenantScope,
    disk: LocalDiskStorageProvider,
    stored: TenantStoredFile,
) -> Found:
    target = reconciliation_target(db, scope=scope, file_id=stored.id)
    return examine_object(disk, scope=scope, target=target)


def test_good_gone_and_one_byte_changed(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider, tmp_path
) -> None:
    stored = _file(db, scope, disk, uuid4())
    path = tmp_path.resolve() / stored.storage_key

    assert _examine(db, scope, disk, stored) is Found.GOOD
    path.write_bytes(PDF.replace(b"body", b"bodz"))
    assert _examine(db, scope, disk, stored) is Found.DAMAGED
    path.unlink()
    assert _examine(db, scope, disk, stored) is Found.MISSING


def test_a_storage_that_does_not_answer_says_nothing_of_the_file(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider, monkeypatch
) -> None:
    stored = _file(db, scope, disk, uuid4())

    def refuse(self, key: str) -> None:
        raise ConnectionError("refused")

    monkeypatch.setattr(LocalDiskStorageProvider, "open", refuse)
    with pytest.raises(StorageUnavailable):
        _examine(db, scope, disk, stored)


def test_a_good_read_brings_a_lost_file_back_and_presence_heals_no_damage(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider
) -> None:
    stored = _file(db, scope, disk, uuid4())
    now = datetime.now(UTC)
    stored.state = str(FileState.MISSING)
    stored.lost_at, stored.lost_by, stored.lost_reason = now, uuid4(), "gone"
    db.flush()
    target = reconciliation_target(db, scope=scope, file_id=stored.id)

    assert record_check(db, target=target, found=Found.GOOD, now=now) == "available"
    assert (stored.lost_at, stored.checked_at, stored.tried_at) == (None, now, now)
    record_check(db, target=target, found=Found.DAMAGED, now=now)
    assert record_presence(db, target=target, exists=True, now=now) == "damaged"


def test_opening_a_marked_file_that_is_there_hands_it_over(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider
) -> None:
    stored = _file(db, scope, disk, uuid4())
    stored.state = str(FileState.MISSING)
    db.flush()

    assert web._back_again(db, scope, stored.id) == FileState.AVAILABLE


def _round(db: Session, scope: TenantScope, *files: TenantStoredFile) -> Round:
    made = Round.within(db, scope)
    for one in files:
        made.look(one.id)
    made.finish()
    return made


def _kept(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider, number: int
) -> list[TenantStoredFile]:
    """Files already found good once."""
    files = [_file(db, scope, disk, uuid4()) for _ in range(number)]
    _round(db, scope, *files)
    return files


def _trouble(db: Session) -> list[str]:
    return [row.trouble for row in db.query(TenantStorageCheck)]


def test_an_empty_volume_marks_nothing_until_a_person_says_it_is_right(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider, tmp_path
) -> None:
    files = _kept(db, scope, disk, 5)
    for one in files:
        (tmp_path.resolve() / one.storage_key).unlink()

    _round(db, scope, *files)
    assert {one.state for one in files} == {"available"}
    assert _trouble(db) == [NONE_THERE]

    assert storage_is_right(db, scope, "local_disk")
    _round(db, scope, *files)
    assert {one.state for one in files} == {"missing"}
    assert not storage_is_right(db, scope, "local_disk")


def test_the_persons_word_ends_when_a_known_file_is_good_again(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider, tmp_path
) -> None:
    files = _kept(db, scope, disk, 4)
    held = {one.id: (tmp_path.resolve() / one.storage_key) for one in files}
    for path in held.values():
        path.unlink()
    _round(db, scope, *files)
    storage_is_right(db, scope, "local_disk")
    held[files[0].id].write_bytes(PDF)

    _round(db, scope, files[0])

    assert [row.confirmed_at for row in db.query(TenantStorageCheck)] == [None]


def test_one_file_gone_of_several_is_marked(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider, tmp_path
) -> None:
    files = _kept(db, scope, disk, 3)
    (tmp_path.resolve() / files[1].storage_key).unlink()

    _round(db, scope, files[1])

    assert files[1].state == "missing"
    assert files[1].missing_observed_at is not None


def test_the_only_file_of_a_storage_waits_for_a_person(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider, tmp_path
) -> None:
    (only,) = _kept(db, scope, disk, 1)
    (tmp_path.resolve() / only.storage_key).unlink()

    _round(db, scope, only)

    assert only.state == "available"
    assert _trouble(db) == [NONE_THERE]


def test_a_storage_that_does_not_answer_marks_nothing(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider, monkeypatch
) -> None:
    files = _kept(db, scope, disk, 7)

    def refuse(self, key: str) -> None:
        raise ConnectionError("refused")

    monkeypatch.setattr(LocalDiskStorageProvider, "open", refuse)
    _round(db, scope, *files)

    assert {one.state for one in files} == {"available"}
    assert _trouble(db) == [UNANSWERED]


def test_many_lost_files_do_not_starve_the_round(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider
) -> None:
    files = _kept(db, scope, disk, 10)
    for one in files[:8]:
        one.state = "missing"
    db.flush()

    day = [file_id for file_id, _, _ in kept._queue(db, scope, 5)]

    assert len([one for one in files[:8] if one.id in day]) == 1
    assert {files[8].id, files[9].id} <= set(day)


def test_the_press_asks_the_right_to_look_after_files(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider
) -> None:
    # nobody of that id: no right, so nothing to mark
    with pytest.raises(LookupError):
        _right_storage(
            HealthContext(None, db, scope.tenant_id), "local_disk", str(uuid4())
        )


def _asker(db: Session, scope: TenantScope) -> SimpleNamespace:
    return SimpleNamespace(
        db=db,
        tenant_id=scope.tenant_id,
        actor_id=str(uuid4()),
        now=datetime.now(UTC),
    )


def test_a_lost_file_keeps_who_when_and_why_and_is_found_again(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider
) -> None:
    (one, _) = _kept(db, scope, disk, 2)
    one.state = "missing"
    db.flush()
    asker = _asker(db, scope)

    _say_lost(asker, one.id, {"why_lost": "the disk failed"})

    assert (str(one.lost_by), one.lost_reason) == (asker.actor_id, "the disk failed")
    with pytest.raises(ActionRefused):
        _say_lost(asker, one.id, {"why_lost": "again"})
    _try_again(asker, one.id, {})
    assert (one.state, one.lost_at) == ("available", None)


@pytest.fixture
def copy(tmp_path_factory, monkeypatch) -> object:
    monkeypatch.setattr(restored, "_COPIES", {})
    monkeypatch.setattr(restored, "_ABSENT", set())
    root = tmp_path_factory.mktemp("copy").resolve()
    restored.name_restored_copy(
        "local_disk", root, beside=tmp_path_factory.mktemp("live")
    )
    return root


def _lost_on_disk(
    db: Session,
    scope: TenantScope,
    disk: LocalDiskStorageProvider,
    tmp_path,
    copy,
    held: bytes | None,
) -> tuple[TenantStoredFile, object]:
    """A file marked missing, whose key the copy holds with ``held``."""
    stored = _file(db, scope, disk, uuid4())
    path = tmp_path.resolve() / stored.storage_key
    path.unlink()
    stored.state = str(FileState.MISSING)
    db.flush()
    if held is not None:
        (copy / stored.storage_key).parent.mkdir(parents=True)
        (copy / stored.storage_key).write_bytes(held)
    return stored, path


def test_a_missing_file_is_put_back_from_the_copy(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider, tmp_path, copy
) -> None:
    stored, path = _lost_on_disk(db, scope, disk, tmp_path, copy, PDF)

    assert put_back(db, scope, stored.id) is Found.GOOD

    assert (stored.state, path.read_bytes()) == ("available", PDF)


@pytest.mark.parametrize("held", [None, b"%PDF-1.7\nother\n%%EOF\n"])
def test_a_copy_without_the_recorded_content_writes_nothing(
    db: Session,
    scope: TenantScope,
    disk: LocalDiskStorageProvider,
    tmp_path,
    copy,
    held: bytes | None,
) -> None:
    stored, path = _lost_on_disk(db, scope, disk, tmp_path, copy, held)

    with pytest.raises(ActionRefused):
        put_back(db, scope, stored.id)

    assert not path.exists()


def test_a_damaged_file_is_swapped_and_its_bytes_queued_to_go(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider, tmp_path, copy
) -> None:
    stored, path = _lost_on_disk(db, scope, disk, tmp_path, copy, PDF)
    path.write_bytes(b"spoiled")
    stored.state = str(FileState.DAMAGED)
    db.flush()

    assert put_back(db, scope, stored.id) is Found.GOOD

    (queued,) = db.query(TenantRemovedObject).all()
    assert path.read_bytes() == PDF
    assert (tmp_path.resolve() / queued.storage_key).read_bytes() == b"spoiled"


def test_a_file_erased_while_the_copy_was_read_does_not_come_back(
    db: Session,
    scope: TenantScope,
    disk: LocalDiskStorageProvider,
    tmp_path,
    copy,
    monkeypatch,
) -> None:
    stored, path = _lost_on_disk(db, scope, disk, tmp_path, copy, PDF)
    read = restored._read_copy

    def erased_meanwhile(*args):
        content = read(*args)
        stored.deleted_at = datetime.now(UTC)
        db.flush()
        return content

    monkeypatch.setattr(restored, "_read_copy", erased_meanwhile)
    with pytest.raises(ActionRefused):
        put_back(db, scope, stored.id)

    assert not path.exists()


def _lines(db: Session, scope: TenantScope, monkeypatch) -> list[tuple[str, ...]]:
    """The section as read; every file here is one anybody may know. The count
    of the others is proven with a private record, on the database."""
    monkeypatch.setattr(health, "file_known", lambda *_args: true())
    return [
        (line.name, line.value, line.state, line.ref)
        for line in health._lines(HealthContext(None, db, scope.tenant_id))
    ]


_NEW = ("New files", "local_disk", WORKING, "")
_CHECKED = "all checked in the last 1 days"


def test_the_health_lines_when_all_is_well(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider, monkeypatch
) -> None:
    _kept(db, scope, disk, 3)

    assert _lines(db, scope, monkeypatch) == [
        _NEW,
        ("Stored files", _CHECKED, WORKING, ""),
    ]


def test_the_health_lines_count_the_missing_and_the_damaged(
    db: Session,
    scope: TenantScope,
    disk: LocalDiskStorageProvider,
    monkeypatch,
    tmp_path,
) -> None:
    files = _kept(db, scope, disk, 5)
    for one in files[:2]:
        (tmp_path.resolve() / one.storage_key).unlink()
    (tmp_path.resolve() / files[2].storage_key).write_bytes(b"spoiled")
    _round(db, scope, *files)

    assert _lines(db, scope, monkeypatch) == [
        _NEW,
        (
            "Stored files",
            f"files not found: 2, damaged: 1, {_CHECKED}",
            NOT_WORKING,
            "",
        ),
    ]


@pytest.mark.parametrize("answers", [True, False])
def test_the_health_line_of_a_storage_that_marked_nothing(
    db: Session,
    scope: TenantScope,
    disk: LocalDiskStorageProvider,
    monkeypatch,
    tmp_path,
    answers: bool,
) -> None:
    """A wrong volume asks a person; a storage that gives no answer does not."""
    files = _kept(db, scope, disk, 6)
    if answers:
        for one in files:
            (tmp_path.resolve() / one.storage_key).unlink()
    else:

        def refuse(self, key: str) -> None:
            raise ConnectionError("refused")

        monkeypatch.setattr(LocalDiskStorageProvider, "open", refuse)
    _round(db, scope, *files)

    said, ref = (
        (health._TROUBLE[NONE_THERE], "local_disk")
        if answers
        else (health._TROUBLE[UNANSWERED], "")
    )
    assert _lines(db, scope, monkeypatch) == [
        _NEW,
        ("Stored files", _CHECKED, WORKING, ""),
        ("local_disk", said, NOT_WORKING, ref),
    ]


_MB = 1_000_000


def _looked(queue: list[tuple[UUID, int, bool]], answers: dict[UUID, str]) -> set[UUID]:
    seen: set[UUID] = set()

    def look(file_id: UUID) -> str:
        seen.add(file_id)
        return answers.get(file_id, "good")

    kept._spend(queue, 2_000 * _MB, look)
    return seen


def test_files_not_found_use_up_none_of_the_days_megabytes() -> None:
    gone = [uuid4() for _ in range(100)]
    there = uuid4()
    queue = [(one, 25 * _MB, True) for one in gone]

    seen = _looked([*queue, (there, 25 * _MB, False)], dict.fromkeys(gone, "missing"))

    assert seen == {*gone, there}


def test_damaged_files_get_a_fifth_of_the_megabytes() -> None:
    bad = [uuid4() for _ in range(100)]
    queue = [(one, 25 * _MB, True) for one in bad]

    assert len(_looked(queue, dict.fromkeys(bad, "damaged"))) == 16


def test_a_large_healthy_file_behind_a_missing_one_is_read() -> None:
    gone, large = uuid4(), uuid4()

    seen = _looked(
        [(gone, 25 * _MB, True), (large, 3_000 * _MB, False)], {gone: "missing"}
    )

    assert large in seen


def test_a_silent_storage_does_not_keep_the_other_unchecked(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider, tmp_path_factory
) -> None:
    class Silent(LocalDiskStorageProvider):
        def open(self, key: str):
            raise ConnectionError("refused")

    other_root = tmp_path_factory.mktemp("second").resolve()
    cleanup.add_storage(LocalDiskStorageProvider(other_root, code="second"))
    quiet = [_file(db, scope, cleanup.installed_provider("second"), uuid4())]
    quiet += [_file(db, scope, cleanup.installed_provider("second"), uuid4())]
    cleanup._BROUGHT["second"] = cleanup._PROVIDERS["second"] = Silent(
        other_root, code="second"
    )
    answering = _file(db, scope, disk, uuid4())
    made = Round.within(db, scope)
    made._stop_after = 1

    for one in (*quiet, answering):
        made.look(one.id)

    assert all(one.tried_at is not None for one in quiet)
    assert answering.checked_at is not None


def test_an_upgrade_that_finds_old_files_raises_no_alarm(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider, monkeypatch
) -> None:
    old = _file(db, scope, disk, uuid4())
    old.created_at = datetime(2020, 1, 1, tzinfo=UTC)
    db.flush()

    assert _lines(db, scope, monkeypatch)[1] == (
        "Stored files",
        "1 not checked yet",
        UNKNOWN,
        "",
    )


def test_a_failed_read_back_after_the_swap_keeps_the_bytes_set_aside(
    db: Session,
    scope: TenantScope,
    disk: LocalDiskStorageProvider,
    tmp_path,
    copy,
    monkeypatch,
) -> None:
    stored, path = _lost_on_disk(db, scope, disk, tmp_path, copy, PDF)
    path.write_bytes(b"spoiled")
    stored.state = str(FileState.DAMAGED)
    db.flush()
    examine = restored.examine_object
    reads: list[int] = []

    def once(*args, **kwargs):
        if reads:
            raise StorageUnavailable("gone quiet")
        reads.append(1)
        return examine(*args, **kwargs)

    monkeypatch.setattr(restored, "examine_object", once)

    assert put_back(db, scope, stored.id) is None

    assert (stored.state, path.read_bytes()) == ("damaged", PDF)
    assert len(db.query(TenantRemovedObject).all()) == 1


def test_a_swap_that_fails_leaves_no_bytes_aside(
    db: Session,
    scope: TenantScope,
    disk: LocalDiskStorageProvider,
    tmp_path,
    monkeypatch,
) -> None:
    stored = _file(db, scope, disk, uuid4())

    def refuse(*_args: object) -> None:
        raise OSError("made up")

    monkeypatch.setattr(local_disk.os, "replace", refuse)
    with pytest.raises(StorageUnavailable):
        disk.replace_damaged(
            stored.storage_key,
            io.BytesIO(PDF),
            aside_key="tenants/aside",
            size_bytes=len(PDF),
            checksum_sha256=stored.checksum_sha256,
        )

    assert not (tmp_path.resolve() / "tenants/aside").exists()


def test_a_copy_that_is_gone_stops_nothing_and_is_said(
    db: Session,
    scope: TenantScope,
    disk: LocalDiskStorageProvider,
    monkeypatch,
    tmp_path_factory,
) -> None:
    monkeypatch.setattr(restored, "_COPIES", {})
    monkeypatch.setattr(restored, "_ABSENT", set())
    live = tmp_path_factory.mktemp("live")

    restored.name_restored_copy("local_disk", live.parent / "gone", beside=live)

    assert restored.restored_copy("local_disk") is None
    assert _lines(db, scope, monkeypatch)[-1][1] == (
        "A restored copy is named and isn't there"
    )


def test_a_storage_with_no_live_file_left_is_no_longer_in_trouble(
    db: Session, scope: TenantScope, disk: LocalDiskStorageProvider, tmp_path
) -> None:
    files = _kept(db, scope, disk, 2)
    for one in files:
        (tmp_path.resolve() / one.storage_key).unlink()
    job = SimpleNamespace(tenant_id=scope.tenant_id)
    kept.run_files_check(kept._OneSession(db), scope, job)
    # it has files and looks wrong: it stays
    assert _trouble(db) == [NONE_THERE]

    for one in files:
        one.deleted_at = datetime.now(UTC)
    db.flush()
    (before,) = [row.updated_at for row in db.query(TenantStorageCheck)]
    kept.run_files_check(kept._OneSession(db), scope, job)

    (row,) = db.query(TenantStorageCheck).all()
    assert (row.trouble, row.trouble_since) == ("", None)
    assert row.updated_at != before
