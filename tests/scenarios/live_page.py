"""A context as the live page builds it: of what a person holds, only the rights
the page looks up. ``cast.acting`` alone hands every right held, which is why a
right nobody looks up was never seen (D-1448, D-1453)."""

from __future__ import annotations

from dotmac_kernel.lists import ListContext, ListSpec
from dotmac_staff_workspace.list_runtime import make_context, permission_codes


def as_page(ctx: ListContext, spec: ListSpec) -> ListContext:
    return make_context(
        ctx.db, ctx.tenant_id, ctx.actor, ctx.can, permission_codes(spec), now=ctx.now
    )
