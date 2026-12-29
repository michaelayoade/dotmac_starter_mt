"""What the files' own tables give a limited runner login: files of the named
uses and no other."""

from __future__ import annotations

from collections.abc import Iterable

from dotmac_kernel.runner_rights import (
    DELETE,
    INSERT,
    SELECT,
    UPDATE,
    Fence,
    RightsPart,
    TableRight,
)


def files_part(*, use_codes: Iterable[str]) -> RightsPart:
    fence = Fence("use_code", tuple(use_codes))
    return RightsPart(
        owner="files",
        framework=True,
        schemas=("mod_files",),
        tables=(
            TableRight(
                "mod_files.stored_files",
                (SELECT, INSERT, UPDATE),
                "write, expire and purge these files",
                fence=fence,
            ),
            TableRight("mod_files.file_links", (SELECT,), "keep a file still used"),
            TableRight("mod_files.file_holds", (SELECT,), "keep a held file"),
            TableRight(
                "mod_files.removed_objects",
                (SELECT, DELETE),
                "delete the bytes of removed files",
                fence=fence,
            ),
            TableRight(
                "mod_files.removed_objects",
                (UPDATE,),
                "lock a queued object before deleting it",
                columns=("updated_at",),
            ),
        ),
    )


__all__ = ["files_part"]
