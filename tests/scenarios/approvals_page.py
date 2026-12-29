"""Answering what waits for approval as the approvals page does: the person's
own list, its Approve button. Written new, not run.
"""

from __future__ import annotations

from uuid import UUID

from dotmac_approvals.lists import ITEM_LIST
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ListContext


def shown(ctx: ListContext, run_id: UUID) -> str | None:
    """The version the person's page holds for the run, as it is now."""
    assert ITEM_LIST.version is not None and ITEM_LIST.version.read is not None
    return ITEM_LIST.version.read(ctx, str(run_id))


def approve(
    ctx: ListContext, run_id: UUID, *, key: str, seen: str | None = None
) -> None:
    """Press Approve on the run, on the version the person was shown: ``seen``
    where the page was read earlier."""
    version = shown(ctx, run_id) if seen is None else seen
    run_action(ctx, ITEM_LIST, "approve", str(run_id), {"note": ""}, version, key=key)
