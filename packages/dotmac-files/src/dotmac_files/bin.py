"""Files in the recycle bin: the part of this module composed beside `records`.

An application that has the recycle bin composes this manifest too. It is kept
apart so that `files` alone does not require `records`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import ModuleManifest
from dotmac_records import RECORD_TYPE_POINT, BinError, delete_record

from dotmac_files.lists import FILE_REMOVAL_POINT, FileRemoval
from dotmac_files.recycle import FILE_RECORD_TYPE, file_record_type

_BIN_DELETE = "records.bin.delete"


def _remove(ctx: Any, file_id: Any) -> bool:
    """Move one file to the bin; False when something keeps it."""
    # Both rights: the files one is asked by the action, this one is the bin's.
    if not ctx.can(_BIN_DELETE):
        return False
    now: datetime = ctx.now
    try:
        delete_record(
            ctx.db,
            tenant_id=ctx.tenant_id,
            code=FILE_RECORD_TYPE,
            record_id=file_id,
            actor_id=UUID(ctx.actor_id),
            now=now,
        )
    except BinError:
        return False
    return True


module = ModuleManifest(
    code="files_bin",
    version="0.1.0a8",
    core=False,
    joins=("files", "records"),
    effects=("none",),
    contributions=(
        Contribution(RECORD_TYPE_POINT, file_record_type()),
        Contribution(FILE_REMOVAL_POINT, FileRemoval(_remove)),
    ),
)

__all__ = ["module"]
