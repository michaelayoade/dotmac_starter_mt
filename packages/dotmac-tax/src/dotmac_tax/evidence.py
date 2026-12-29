"""The files of a filed return are its evidence: never taken off. A wrong one is
said to be replaced by another, with why, and both stay."""

from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.doctype_resource import KeptFiles
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from sqlalchemy import select

from dotmac_tax.models import TaxReturnFileReplacement


def replaced(
    ctx: ListContext, return_id: UUID, file_id: UUID, by_file_id: UUID, why: str
) -> None:
    ctx.db.add(
        TaxReturnFileReplacement(
            tenant_id=ctx.tenant_id,
            return_id=return_id,
            file_id=file_id,
            by_file_id=by_file_id,
            reason=why[:500],
            replaced_by_id=UUID(ctx.actor_id),
            replaced_at=ctx.now,
        )
    )
    ctx.db.flush()


def notes(ctx: ListContext, return_id: UUID) -> Mapping[UUID, str]:
    rows = ctx.db.scalars(
        select(TaxReturnFileReplacement).where(
            TaxReturnFileReplacement.tenant_id == ctx.tenant_id,
            TaxReturnFileReplacement.return_id == return_id,
        )
    ).all()
    said = {}
    for row in rows:
        person = ctx.db.get(Party, row.replaced_by_id)
        name = person.display_name if person is not None else ""
        day = company_day(ctx.db, ctx.tenant_id, row.replaced_at)
        said[row.file_id] = f"Replaced on {day:%Y-%m-%d} by {name}: {row.reason}"
    return said


KEPT_EVIDENCE = KeptFiles(
    ("filed", "accepted", "rejected", "superseded"), replaced, notes
)

__all__ = ["KEPT_EVIDENCE"]
