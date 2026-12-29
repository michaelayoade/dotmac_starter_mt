"""On a return layout: the accounts still to set before a return can be filed."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from dotmac_kernel.booking import LedgerRefusal, bound_ledger
from dotmac_kernel.lists import ListContext
from dotmac_kernel.records import Entry as Listed

from dotmac_tax import books
from dotmac_tax.models import StatutoryReportDefinition


def missing_section(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Listed]:
    row = ctx.db.get(StatutoryReportDefinition, UUID(str(record_id)))
    if row is None or row.tenant_id != ctx.tenant_id:
        return []
    try:
        ledger = bound_ledger()
    except LedgerRefusal:
        return []
    asked = getattr(ledger, "unset_roles", None)
    if asked is None:
        return []
    found = asked(
        ctx.db,
        tenant_id=ctx.tenant_id,
        owner=books.OWNER,
        keys={books.RETURN_KEY: row.code},
    )
    return [
        Listed(use, ctx.now, "", f"No account yet: set it under Use for, {use}")
        for use in found
    ][offset : offset + limit]


__all__ = ["missing_section"]
