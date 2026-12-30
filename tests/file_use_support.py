"""Install file uses the way an application does: as manifest contributions.

``LOGO_USE`` is the declaration an application (or Brand Profiles) makes.
"""

from __future__ import annotations

import struct
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from dotmac_files import FILE_USES_POINT, FileUse
from dotmac_files.manifest import module as files
from dotmac_files.uses import SETTINGS_DOMAIN
from dotmac_kernel import contributions
from dotmac_kernel.contributions import (
    Contribution,
    ContributionRegistry,
    install_contributions,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.setting_domains import (
    SettingDomainRegistry,
    active_setting_domains,
    install_setting_domains,
)
from dotmac_kernel.settings_resolver import _REGISTRY, upsert_by_key
from sqlalchemy.orm import Session

_PICTURES = (".png", ".jpg", ".jpeg", ".webp")
LOGO_USE = FileUse(
    code="brand_profiles.logo",
    label="Logo",
    extensions=_PICTURES,
    choosable=_PICTURES,
    max_bytes=2 * 1024 * 1024,
    max_bytes_ceiling=10 * 1024 * 1024,
    tenant_only=True,
)


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + bytes(4)


#: The smallest complete pictures: the logo use refuses truncated ones.
PNG = (
    b"\x89PNG\r\n\x1a\n"
    + _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
    + _chunk(b"IDAT", b"\x00" * 8)
    + _chunk(b"IEND", b"")
)
JPEG = (
    b"\xff\xd8\xff\xe0\x00\x04\x00\x00"
    b"\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00"
    b"\xff\xda\x00\x02\x00\xff\xd9"
)
WEBP = (
    b"RIFF\x16\x00\x00\x00WEBPVP8 \x0a\x00\x00\x00"
    b"\x00\x00\x00\x9d\x01\x2a\x01\x00\x01\x00"
)


@contextmanager
def declared(*uses: FileUse) -> Iterator[None]:
    """Uses added to those already installed; restored afterwards."""
    before, specs = contributions._active, set(_REGISTRY)
    present = (before or {}).get(FILE_USES_POINT, ())
    wanted = {use.code: use for use in (*present, *uses)}
    owner = ModuleManifest(
        code="uses_under_test",
        version="1.0.0",
        dependencies=("files",),
        contributions=tuple(
            Contribution(FILE_USES_POINT, use) for use in wanted.values()
        ),
    )
    install_contributions(ContributionRegistry([files, owner]))
    try:
        yield
    finally:
        contributions._active = before
        for key in set(_REGISTRY) - specs:
            del _REGISTRY[key]


def switch_purge_on(db: Session, tenant_id: uuid.UUID, *use_codes: str) -> None:
    """Turn the deleting of bytes on, as an administrator would: for the named
    uses, and for files with no use. It is off until someone does."""
    previous = active_setting_domains()
    install_setting_domains(SettingDomainRegistry([("files", "files")]))
    try:
        for key in (*(f"{code}.purge" for code in use_codes), "purge_without_use"):
            upsert_by_key(db, SETTINGS_DOMAIN, key, True, tenant_id=tenant_id)
        db.flush()
    finally:
        install_setting_domains(previous)
