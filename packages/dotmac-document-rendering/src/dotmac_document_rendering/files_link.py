"""Issued documents are kept with the application's files. Runs exactly when
document rendering and files both run. An application that keeps them elsewhere
installs its own first: nothing here replaces it."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_files import (
    FILE_USES_POINT,
    DeclaredFileStore,
    FileUse,
    StorageNotInstalled,
    application_storage,
)
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy.orm import Session

from dotmac_document_rendering import screens
from dotmac_document_rendering.wanted import keep_issued_in

_OWNER: Final = "document_rendering_files"
USE: Final = FileUse(
    code="document_rendering_files.issued",
    label="Issued documents",
    extensions=(".pdf",),
    choosable=(".pdf",),
    max_bytes=10 * 1024 * 1024,
    tenant_only=True,
)
_TITLE: Final = LocalizedText(
    "document_rendering_files.settings", "Issued document files"
)
_MANAGE: Final = "files.settings.manage"


class _Files(DeclaredFileStore):
    def place_hold(
        self,
        db: Session,
        *,
        scope: Any,
        file_id: UUID,
        reason: str,
        placed_by: UUID,
        now: datetime,
    ) -> object:
        return self.hold(
            db,
            scope=scope,
            file_id=file_id,
            reason=reason,
            placed_by=placed_by,
            now=now,
        )


_made: list[_Files] = []


def issued_store() -> _Files | None:
    """The store of issued documents; None while no storage is said."""
    if not _made:
        try:
            _made.append(_Files(application_storage(), USE.code))
        except StorageNotInstalled:
            return None
    return _made[0]


def _store() -> _Files | None:
    files = issued_store()
    if files is not None and screens._installed is None:
        screens.install_issued_documents(files, base="/admin")
    return files


keep_issued_in(_store)

module = ModuleManifest(
    code=_OWNER,
    version="0.1.0",
    joins=("document_rendering", "files"),
    effects=("none",),
    contributions=(Contribution(FILE_USES_POINT, USE),),
    settings_pages=(
        SettingsPageSpec(
            code="document_rendering_files.files",
            title=_TITLE,
            group="files",
            fields=tuple(
                SettingsField("files", f"{USE.code}.{name}", widget, section="files")
                for name, widget in (
                    ("extensions", "list_of_values"),
                    ("max_bytes", "number"),
                    ("purge", "switch"),
                )
            ),
            sections=(
                SettingsSection(
                    "files",
                    LocalizedText("document_rendering_files.section", "Files"),
                ),
            ),
            read=_MANAGE,
            manage=_MANAGE,
        ),
    ),
    words=(_TITLE,),
)

__all__ = ["USE", "issued_store", "module"]
