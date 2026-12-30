"""A declared file store, driven by the logo declaration (B5 behaviour)."""

from __future__ import annotations

import io
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import IO, Protocol
from uuid import UUID, uuid4

import pytest
from dotmac_files.contracts import (
    FileHeld,
    ForeignScopeFile,
    IntegrityMismatch,
    InvalidFileRef,
    ReadTypeNotAllowed,
    StoredFileNotFound,
    UnsafeFile,
    WrongFileUse,
)
from dotmac_files.providers import StorageProvider
from dotmac_files.store import DeclaredFileStore
from dotmac_kernel.cache import PlatformScope, TenantScope
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from tests.file_use_support import JPEG, LOGO_USE, PNG, WEBP, declared

CEILING_MAX_BYTES = LOGO_USE.max_bytes_ceiling
DEFAULT_MAX_BYTES = LOGO_USE.max_bytes


def _store(provider) -> DeclaredFileStore:
    return DeclaredFileStore(provider, LOGO_USE.code)


@pytest.fixture(autouse=True)
def _logo_use():
    with declared(LOGO_USE):
        yield


GIF = b"GIF89a" + b"\x00" * 32
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


class MemoryProvider(StorageProvider):
    code = "memory"

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put(
        self,
        key: str,
        content: IO[bytes],
        *,
        content_type: str,
        size_bytes: int,
        checksum_sha256: str,
    ) -> None:
        self.objects[key] = content.read()

    def open(self, key: str) -> io.BytesIO:
        return io.BytesIO(self.objects[key])

    def exists(self, key: str) -> bool:
        return key in self.objects

    def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    def list(self, prefix: str):
        return ()


class LogoFiles(Protocol):
    """The shape Brand Profiles declares; a stand-in here, not an import."""

    def save(self, db, *, scope, filename, media_type, chunks) -> UUID: ...

    def read_target(self, db, *, scope, file_ref): ...

    def read_checked(self, *, scope, target): ...


@pytest.fixture
def db() -> Iterator[Session]:
    from dotmac_files.models import (
        PlatformStoredFile,
        TenantFileHold,
        TenantFileLink,
        TenantStoredFile,
    )
    from dotmac_kernel.models import Tenant
    from dotmac_kernel.settings_models import DomainSetting

    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_files": None}},
    )
    Tenant.__table__.create(engine)
    DomainSetting.__table__.create(engine)
    TenantStoredFile.__table__.create(engine)
    TenantFileHold.__table__.create(engine)
    TenantFileLink.__table__.create(engine)
    PlatformStoredFile.__table__.create(engine)
    with Session(engine) as session:
        yield session


def _save(store, db, scope, name, media, payload, **kw):
    return store.save(
        db, scope=scope, filename=name, media_type=media, chunks=[payload], **kw
    )


def test_it_fits_the_brand_files_shape() -> None:
    store: LogoFiles = _store(MemoryProvider())
    assert callable(store.save) and callable(store.read_checked)


@pytest.mark.parametrize(
    ("name", "media", "payload"),
    [
        ("logo.png", "image/png", PNG),
        ("logo.jpg", "image/jpeg", JPEG),
        ("logo.jpeg", "image/jpeg", JPEG),
        ("logo.webp", "image/webp", WEBP),
    ],
)
def test_png_jpeg_and_webp_are_saved_and_read_back_checked(
    db: Session, name: str, media: str, payload: bytes
) -> None:
    provider = MemoryProvider()
    store = _store(provider)
    scope = TenantScope(uuid4())
    file_id = _save(store, db, scope, name, media, payload)
    target = store.read_target(db, scope=scope, file_ref=str(file_id))
    db.rollback()
    verified = store.read_checked(scope=scope, target=target)
    assert verified.content == payload and verified.media_type == media


@pytest.mark.parametrize(
    ("name", "media", "payload"),
    [
        ("doc.pdf", "application/pdf", b"%PDF-1.4 x"),  # wrong type
        ("anim.gif", "image/gif", GIF),  # an image, but not a brand type
        ("logo.svg", "image/svg+xml", SVG),  # no SVG
        ("logo.png", "image/png", SVG),  # SVG dressed as PNG
        ("logo.png", "image/png", JPEG),  # false type: JPEG bytes as PNG
        ("logo.jpg", "image/jpeg", PNG),  # false type the other way
        ("logo.webp", "image/png", WEBP),  # extension and declared type disagree
        ("logo.png", "image/png", b"not an image at all"),
        ("logo.png", "image/png", b""),  # empty
        ("logo.png.exe", "image/png", PNG),
        ("../../logo.png", "image/png", PNG),
    ],
)
def test_wrong_false_and_unsafe_files_are_refused_and_nothing_is_stored(
    db: Session, name: str, media: str, payload: bytes
) -> None:
    provider = MemoryProvider()
    store = _store(provider)
    with pytest.raises(UnsafeFile):
        _save(store, db, TenantScope(uuid4()), name, media, payload)
    assert provider.objects == {}


def test_a_truncated_logo_is_refused(db: Session) -> None:
    provider = MemoryProvider()
    for name, media, payload in (
        ("logo.png", "image/png", PNG),
        ("logo.jpg", "image/jpeg", JPEG),
        ("logo.webp", "image/webp", WEBP),
    ):
        with pytest.raises(UnsafeFile):
            _save(_store(provider), db, TenantScope(uuid4()), name, media, payload[:-4])
    assert provider.objects == {}


def test_oversize_is_refused_by_the_limit_given_and_by_the_ceiling(
    db: Session,
) -> None:
    provider = MemoryProvider()
    store = _store(provider)
    scope = TenantScope(uuid4())
    big = PNG + b"\x00" * 2000
    with pytest.raises(UnsafeFile):
        _save(store, db, scope, "logo.png", "image/png", big, max_bytes=1000)
    with pytest.raises(UnsafeFile):  # one byte over the default 2 MiB, streamed
        store.save(
            db,
            scope=scope,
            filename="logo.png",
            media_type="image/png",
            chunks=[PNG, b"\x00" * DEFAULT_MAX_BYTES],
        )
    assert provider.objects == {}
    for bad in (0, -1, CEILING_MAX_BYTES + 1, True, 2.5):
        with pytest.raises(ValueError):
            store.policy(db, scope=scope, max_bytes=bad)  # type: ignore[arg-type]


def test_a_file_exactly_at_the_limit_is_accepted(db: Session) -> None:
    provider = MemoryProvider()
    store = _store(provider)
    scope = TenantScope(uuid4())
    payload = PNG + b"\x00" * (1000 - len(PNG))
    prepared = store.upload(
        scope=scope,
        policy=store.policy(db, scope=scope, max_bytes=1000),
        filename="logo.png",
        media_type="image/png",
        chunks=[payload],
    )
    assert prepared.size_bytes == 1000 and prepared.use_code == LOGO_USE.code


def test_a_platform_scope_is_refused_everywhere(db: Session) -> None:
    store = _store(MemoryProvider())
    with pytest.raises(ForeignScopeFile):
        _save(store, db, PlatformScope(), "logo.png", "image/png", PNG)
    with pytest.raises(ForeignScopeFile):
        store.read_target(db, scope=PlatformScope(), file_ref=uuid4())


def test_two_tenants_never_see_each_others_logo(db: Session) -> None:
    provider = MemoryProvider()
    store = _store(provider)
    one, two = TenantScope(uuid4()), TenantScope(uuid4())
    file_id = _save(store, db, one, "logo.png", "image/png", PNG)
    # the other tenant cannot even load the id
    with pytest.raises(StoredFileNotFound):
        store.read_target(db, scope=two, file_ref=file_id)
    # a target for tenant one, presented as tenant two, is refused before any read
    target = store.read_target(db, scope=one, file_ref=file_id)
    with pytest.raises(ForeignScopeFile):
        store.read_checked(scope=two, target=target)
    # each tenant's object sits under its own prefix
    assert all(
        key.startswith(f"tenants/{one.tenant_id}/files/") for key in provider.objects
    )


def test_a_path_like_or_numeric_reference_is_refused(db: Session) -> None:
    store = _store(MemoryProvider())
    scope = TenantScope(uuid4())
    for bad in ("1", "../x", "tenants/a/files/b", 7):
        with pytest.raises((InvalidFileRef, TypeError)) as caught:
            store.read_target(db, scope=scope, file_ref=bad)  # type: ignore[arg-type]
        assert "UUID" in str(caught.value) or isinstance(caught.value, TypeError)


def test_altered_stored_bytes_are_refused_on_read(db: Session) -> None:
    provider = MemoryProvider()
    store = _store(provider)
    scope = TenantScope(uuid4())
    file_id = _save(store, db, scope, "logo.png", "image/png", PNG)
    target = store.read_target(db, scope=scope, file_ref=file_id)
    key = next(iter(provider.objects))
    provider.objects[key] = PNG[:-1] + b"\x01"  # same length, different bytes
    with pytest.raises(IntegrityMismatch):
        store.read_checked(scope=scope, target=target)
    provider.objects[key] = SVG  # swapped for script
    with pytest.raises(IntegrityMismatch):
        store.read_checked(scope=scope, target=target)


def test_a_stored_type_outside_the_brand_set_is_refused_on_read(db: Session) -> None:
    """A GIF stored by another route in this tenant is not readable as a logo."""
    from dotmac_files.contracts import FilePolicy
    from dotmac_files.physical import prepare_upload
    from dotmac_files.service import stage_file

    provider = MemoryProvider()
    scope = TenantScope(uuid4())
    prepared = prepare_upload(
        provider,
        scope=scope,
        policy=FilePolicy(
            max_bytes=1000,
            allowed_extensions=frozenset({".gif"}),
            allowed_media_types=frozenset({"image/gif"}),
        ),
        original_filename="a.gif",
        declared_media_type="image/gif",
        chunks=[GIF],
    )
    stage_file(db, prepared=replace(prepared, use_code=LOGO_USE.code))
    store = _store(provider)
    target = store.read_target(db, scope=scope, file_ref=prepared.id)
    with pytest.raises(ReadTypeNotAllowed):
        store.read_checked(scope=scope, target=target)


def test_staging_the_same_prepared_file_twice_is_idempotent(db: Session) -> None:
    store = _store(MemoryProvider())
    scope = TenantScope(uuid4())
    prepared = store.upload(
        scope=scope,
        policy=store.policy(db, scope=scope),
        filename="logo.png",
        media_type="image/png",
        chunks=[PNG],
    )
    assert store.stage(db, prepared) == store.stage(db, prepared) == prepared.id


def test_a_held_file_cannot_be_discarded_and_another_use_cannot_be_held(
    db: Session,
) -> None:
    store = _store(MemoryProvider())
    scope = TenantScope(uuid4())
    file_id = _save(store, db, scope, "logo.png", "image/png", PNG)
    now = datetime(2026, 1, 1, tzinfo=UTC)
    who = uuid4()
    with declared(replace(LOGO_USE, code="documents.issued")):
        other = DeclaredFileStore(MemoryProvider(), "documents.issued")
        with pytest.raises(WrongFileUse):
            other.hold(
                db,
                scope=scope,
                file_id=file_id,
                reason="issued",
                placed_by=who,
                now=now,
            )
    held = store.hold(
        db, scope=scope, file_id=file_id, reason="issued", placed_by=who, now=now
    )
    assert held.file_id == file_id
    with pytest.raises(FileHeld):
        store.discard(db, scope=scope, file_ref=file_id, now=now)


@pytest.mark.parametrize("stored_as", ["imports.upload", None])
def test_a_file_of_another_use_is_not_read(db: Session, stored_as) -> None:
    from dotmac_files.models import TenantStoredFile

    store = _store(MemoryProvider())
    scope = TenantScope(uuid4())
    file_id = _save(store, db, scope, "logo.png", "image/png", PNG)
    db.query(TenantStoredFile).filter_by(id=file_id).update({"use_code": stored_as})
    with pytest.raises(WrongFileUse):
        store.read_target(db, scope=scope, file_ref=file_id)
