"""Who took a bank file, and the action that hands it over."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.record_actions import GivenFile
from dotmac_kernel.records import Entry
from dotmac_kernel.suggestions import Suggestion
from sqlalchemy import select

from dotmac_banking.models import BankFile, BankFileTake
from dotmac_banking.outside import maker


def takes(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    file = ctx.db.get(BankFile, UUID(record_id))
    if file is None or file.tenant_id != ctx.tenant_id:
        return ()
    rows = ctx.db.execute(
        select(BankFileTake, Party.display_name)
        .outerjoin(Party, Party.id == BankFileTake.taken_by_id)
        .where(BankFileTake.tenant_id == ctx.tenant_id, BankFileTake.file_id == file.id)
        .order_by(BankFileTake.taken_at.desc())
    ).all()
    found = [
        Entry(str(take.id), take.taken_at, name or "", take.reason)
        for take, name in rows
    ]
    return found[offset : offset + limit]


def layout_choices(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    return maker().choices(ctx, record_id)


def take_file(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> GivenFile:
    return maker().take(ctx, record_id, values)


__all__ = ["layout_choices", "take_file", "takes"]
