"""A declared version for test lists whose reader rows carry a ``version``."""

from __future__ import annotations

from typing import Any

from dotmac_kernel.lists import VersionSpec


def row_version(reader: Any, key: str = "version") -> VersionSpec:
    """The version is the row's ``key`` as text; read fresh from the reader."""

    def read(ctx: Any, record_id: str) -> str | None:
        found = reader.records(ctx, [record_id]).get(record_id)
        return None if found is None else str(found.get(key))

    return VersionSpec(of=lambda row: str(row.get(key)), read=read)
