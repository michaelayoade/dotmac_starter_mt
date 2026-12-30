"""One file on several records, replacing, access through a record, types."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest
from dotmac_files import (
    RECORD_FILES_POINT,
    FileAlreadyLinked,
    FileInUse,
    FilePolicy,
    FileUse,
    LocalDiskStorageProvider,
    RecordFiles,
    UnsafeFile,
    attach_file,
    list_file_links,
    list_file_versions,
    may_see_file,
    prepare_upload,
    release_file_link,
    replace_file,
    request_deletion,
    stage_file,
)
from dotmac_files.content import check_svg
from dotmac_files.manifest import module as files
from dotmac_files.models import TenantFileHold, TenantFileLink, TenantStoredFile
from dotmac_kernel import contributions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    Contribution,
    ContributionRegistry,
    install_contributions,
)
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

NOW = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)
PDF = b"%PDF-1.7\nbody\nstartxref\n9\n%%EOF\n"
CLAIM = "expenses.claim"
SCOPE = TenantScope(uuid.uuid4())


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_files": None}},
    )
    for model in (TenantStoredFile, TenantFileLink, TenantFileHold):
        model.__table__.create(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def _upload(db: Session, root: Path) -> uuid.UUID:
    prepared = prepare_upload(
        LocalDiskStorageProvider(root),
        scope=SCOPE,
        policy=FilePolicy(1000, frozenset({".pdf"}), frozenset({"application/pdf"})),
        original_filename="r.pdf",
        declared_media_type="application/pdf",
        chunks=[PDF],
    )
    return stage_file(db, prepared=prepared).id


def _attach(db: Session, file_id: uuid.UUID, record: uuid.UUID, **more: object):
    return attach_file(
        db,
        scope=SCOPE,
        file_id=file_id,
        record_type=CLAIM,
        record_id=record,
        now=NOW,
        **more,
    )


def _release(db: Session, file_id: uuid.UUID, record: uuid.UUID):
    return release_file_link(
        db,
        scope=SCOPE,
        file_id=file_id,
        record_type=CLAIM,
        record_id=record,
        now=NOW,
    )


def _delete(db: Session, file_id: uuid.UUID) -> None:
    request_deletion(db, scope=SCOPE, file_id=file_id, now=NOW)


def test_a_shared_file_goes_only_when_the_last_record_lets_go(
    db: Session, tmp_path: Path
) -> None:
    file_id, one, two = _upload(db, tmp_path), uuid.uuid4(), uuid.uuid4()
    _attach(db, file_id, one)
    with pytest.raises(FileAlreadyLinked):
        _attach(db, file_id, two)
    _attach(db, file_id, two, shared=True, name="copy.pdf")
    assert _release(db, file_id, one) is not None
    with pytest.raises(FileInUse):
        _delete(db, file_id)
    assert _release(db, file_id, two) is not None
    _delete(db, file_id)


def test_replacing_keeps_the_earlier_version_until_the_record_lets_go(
    db: Session, tmp_path: Path
) -> None:
    first, second, record = _upload(db, tmp_path), _upload(db, tmp_path), uuid.uuid4()
    _attach(db, first, record)
    replace_file(
        db,
        scope=SCOPE,
        record_type=CLAIM,
        record_id=record,
        file_id=first,
        new_file_id=second,
        now=NOW,
    )
    current = list_file_links(db, scope=SCOPE, record_type=CLAIM, record_id=record)
    assert [item.file_id for item in current] == [second]
    versions = list_file_versions(
        db, scope=SCOPE, record_type=CLAIM, record_id=record, file_id=second
    )
    assert [item.file_id for item in versions] == [second, first]
    with pytest.raises(FileInUse):
        _delete(db, first)
    released = _release(db, second, record)
    assert released is not None and released.earlier_file_ids == (first,)
    _delete(db, first)
    _delete(db, second)


@contextmanager
def _records(may_see: dict[uuid.UUID, set[uuid.UUID]]) -> Iterator[None]:
    """A module that says which person sees which record."""

    def check(db, *, scope, person_id, holds, record_id) -> bool:
        return person_id in may_see.get(record_id, set())

    owner = ModuleManifest(
        code="records_under_test",
        version="1.0.0",
        dependencies=("files",),
        # the made-up record is named as expenses' own, which is not composed
        works_with=("expenses",),
        contributions=(Contribution(RECORD_FILES_POINT, RecordFiles(CLAIM, check)),),
    )
    before = contributions._active
    install_contributions(ContributionRegistry([files, owner]))
    try:
        yield
    finally:
        contributions._active = before


def test_only_who_may_see_the_record_may_see_its_file(
    db: Session, tmp_path: Path
) -> None:
    file_id, mine, theirs = _upload(db, tmp_path), uuid.uuid4(), uuid.uuid4()
    reader, stranger = uuid.uuid4(), uuid.uuid4()
    _attach(db, file_id, mine)

    def sees(person: uuid.UUID, record: uuid.UUID, kind: str = CLAIM) -> bool:
        return may_see_file(
            db,
            scope=SCOPE,
            record_type=kind,
            record_id=record,
            file_id=file_id,
            person_id=person,
            holds=lambda code: True,
        )

    with _records({mine: {reader}, theirs: {stranger}}):
        assert sees(reader, mine)
        assert not sees(stranger, mine)
        # A record the person sees does not open a file it does not hold.
        assert not sees(stranger, theirs)
        # A kind of record nobody answers for shows nothing.
        assert not sees(reader, mine, "expenses.other")


def test_a_use_takes_a_running_type_only_by_naming_it() -> None:
    plain = FileUse(code="a.b", label="B", extensions=(".pdf",), max_bytes=10)
    assert ".svg" not in plain.permitted and ".html" not in plain.permitted
    with pytest.raises(ValueError, match="never uploaded"):
        FileUse(
            code="a.c",
            label="C",
            extensions=(".html",),
            choosable=(".html",),
            max_bytes=10,
        )


_SVG = '<svg xmlns="http://www.w3.org/2000/svg">{}</svg>'


@pytest.mark.parametrize(
    "body",
    [
        "<script>x()</script>",
        '<rect onload="x()"/>',
        '<a href="javascript:x()"/>',
        '<image href="http://192.0.2.1/a.png"/>',
        "<foreignObject/>",
        '<rect style="fill:url(http://192.0.2.1/a)"/>',
        "<style>@import 'x.css';</style>",
    ],
)
def test_an_svg_that_runs_or_fetches_is_refused(body: str) -> None:
    import io

    with pytest.raises(UnsafeFile):
        check_svg(io.BytesIO(_SVG.format(body).encode()))


def test_a_drawing_svg_passes() -> None:
    import io

    check_svg(io.BytesIO(_SVG.format('<path d="M0 0h1"/>').encode()))


def test_removal_is_offered_only_where_the_recycle_bin_is_composed() -> None:
    from dotmac_files import lists

    before = contributions._active
    install_contributions(ContributionRegistry([files]))
    try:
        assert not lists._can_be_removed({})
    finally:
        contributions._active = before
