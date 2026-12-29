"""Where the company's logo, dark logo and icon are kept (D-678).

Brand Profiles takes any file store of its shape and imports none; the
application passes it one. Both assemblies compose this and both entry points
call ``bind``.
"""

from __future__ import annotations

from typing import Any, Final

from dotmac_files import FILE_USES_POINT, FileUse, application_storage
from dotmac_files.store import DeclaredFileStore
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText

_TYPES: Final = (".png", ".jpg", ".jpeg", ".webp")
USE: Final = FileUse(
    code="brand_pictures.picture",
    label="Logo and icon",
    extensions=_TYPES,
    choosable=_TYPES,
    max_bytes=2 * 1024 * 1024,
    tenant_only=True,
)

_TITLE: Final = LocalizedText("brand_pictures.settings", "Logo and icon files")
_MANAGE: Final = "files.settings.manage"

module: Final = ModuleManifest(
    code="brand_pictures",
    version="0.1.0",
    core=False,
    dependencies=("files", "brand_profiles"),
    contributions=(Contribution(FILE_USES_POINT, USE),),
    settings_pages=(
        SettingsPageSpec(
            code="brand_pictures.files",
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
                    "files", LocalizedText("brand_pictures.section", "Files")
                ),
            ),
            read=_MANAGE,
            manage=_MANAGE,
        ),
    ),
    words=(_TITLE,),
)


def bind(app: Any) -> None:
    from dotmac_brand_profiles.assets import BrandAssetBinding

    app.state.brand_files = BrandAssetBinding(
        files=DeclaredFileStore(application_storage(), USE.code),
        scope_for=TenantScope,
        # ends the read before the bytes are fetched
        release=lambda db: db.rollback(),
    )


__all__ = ["USE", "bind", "module"]
