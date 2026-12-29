"""One document issued end to end over the real files and numbering modules.

Runs only where ``dotmac-files`` has declared file stores and holds. The real
files store saves and reads the PDF, the real hold keeps it, a stored logo is
read through ``file_read_targets``/``read_files`` and the real engine renders.
"""

from __future__ import annotations

import os
import sys
import uuid
from collections.abc import Iterator
from io import BytesIO

import dotmac_files
import pytest
from dotmac_document_rendering import (
    AssetAccess,
    PdfRefused,
    file_assets_violations,
    issue_document,
    make_pdf,
    reprint_document,
)
from dotmac_kernel.cache import TenantScope

from tests.file_use_support import declared
from tests.test_document_issue_postgres import (
    NOW,
    _numbering,
    _request,
    _session,
    _tenant,
    database,  # noqa: F401 - the composed scratch database
)

pytestmark = pytest.mark.skipif(
    not (
        hasattr(dotmac_files, "DeclaredFileStore")
        and hasattr(dotmac_files, "place_hold")
    ),
    reason="needs dotmac-files declared stores and holds (local/files-reports)",
)

PDF_USE, LOGO_USE = "documents.issued_pdf", "expenses.claim_logo"


@pytest.fixture(autouse=True)
def _engine() -> None:
    try:
        import weasyprint  # noqa: F401
    except (ImportError, OSError):
        if sys.platform == "darwin" and os.environ.get("DOTMAC_MAC_WITHOUT_PANGO"):
            pytest.skip("a Mac without Pango, as the run says")
        pytest.fail("Pango missing")


_USES = (
    dotmac_files.FileUse(
        code=PDF_USE,
        label="Issued documents",
        extensions=(".pdf",),
        choosable=(".pdf",),
        max_bytes=4 * 1024 * 1024,
        tenant_only=True,
    ),
    dotmac_files.FileUse(
        code=LOGO_USE,
        label="Claim logos",
        extensions=(".png",),
        choosable=(".png",),
        max_bytes=1024 * 1024,
        tenant_only=True,
    ),
)


@pytest.fixture
def declared_uses() -> Iterator[None]:
    with declared(*_USES):
        yield


class Files:
    """The register's port, as an assembly composes it."""

    def __init__(self, provider) -> None:
        store = dotmac_files.DeclaredFileStore(provider, PDF_USE)
        self.save = store.save
        self.read_target = store.read_target
        self.read_checked = store.read_checked
        self.place_hold = dotmac_files.place_hold


class Assets:
    """The renderer's reader, as ``FileAssets`` describes it."""

    def __init__(self, db, provider) -> None:
        self.db, self.provider = db, provider

    def read(self, access, file_id, *, max_bytes):
        targets = dotmac_files.file_read_targets(
            self.db,
            scope=access.scope,
            use_code=access.use_code,
            file_ids=[file_id],
        )
        return dotmac_files.read_files(
            [self.provider],
            scope=access.scope,
            use_code=access.use_code,
            targets=targets,
            max_total_bytes=max_bytes,
            max_file_bytes=max_bytes,
        )[0].content


def _logo(db, provider, scope) -> uuid.UUID:
    from PIL import Image

    out = BytesIO()
    Image.new("RGB", (8, 8), "red").save(out, format="PNG")
    return dotmac_files.DeclaredFileStore(provider, LOGO_USE).save(
        db,
        scope=scope,
        filename="logo.png",
        media_type="image/png",
        chunks=[out.getvalue()],
    )


def test_issue_and_reprint_over_the_real_files_module(
    database,  # noqa: F811
    tmp_path,
    declared_uses,
) -> None:
    admin_url, app_url = database
    tenant, other = _tenant(admin_url), _tenant(admin_url)
    scope = TenantScope(tenant)
    provider = dotmac_files.LocalDiskStorageProvider(tmp_path)
    with _session(app_url, other) as db:
        theirs = _logo(db, provider, TenantScope(other))
        db.commit()

    with _session(app_url, tenant) as db:
        logo = _logo(db, provider, scope)
        reader, access = Assets(db, provider), AssetAccess(scope, LOGO_USE)
        number = _numbering(db, scope)

        def render(value):
            return make_pdf(
                f'<h1>{value}</h1><img src="stored-file:{logo}">',
                files=reader,
                access=access,
            )

        files = Files(provider)
        issued = issue_document(
            db,
            scope=scope,
            request=_request("e2e", uuid.uuid4()),
            render=render,
            files=files,
            number=number,
        )
        content = reprint_document(db, scope=scope, document_id=issued.id, files=files)
        assert content.startswith(b"%PDF-")
        assert len(content) == issued.size_bytes
        assert issued.number and issued.omitted_assets == []
        with pytest.raises(dotmac_files.FileHeld):
            dotmac_files.request_deletion(
                db, scope=scope, file_id=issued.file_id, now=NOW
            )
        assert (
            file_assets_violations(
                reader,
                access,
                readable=logo,
                other_organisation=theirs,
                unknown=uuid.uuid4(),
            )
            == ()
        )
        # A file of another use is not an asset of this one.
        for foreign in (issued.file_id, theirs):
            with pytest.raises(PdfRefused) as refused:
                make_pdf(
                    f'<img src="stored-file:{foreign}">', files=reader, access=access
                )
            assert refused.value.code == "file_not_available"
