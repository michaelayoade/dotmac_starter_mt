"""The approvals routes. Every page is a declared list or record (``lists`` and
``manage``), drawn by the shared pages; this module writes no handler and no
template."""

from __future__ import annotations

from dotmac_kernel.lists import list_slot
from dotmac_kernel.page_addresses import set_kind_page, set_route_page
from dotmac_kernel.records import record_slot
from fastapi import APIRouter

from dotmac_approvals.lists import ITEM_KIND, ITEM_LIST, READ, RUN_LIST
from dotmac_approvals.manage import MANAGE_LISTS

LISTS = (ITEM_LIST, RUN_LIST, *MANAGE_LISTS)

router = APIRouter(prefix="/approvals", tags=["web"])

for _spec in LISTS:
    list_slot(
        router,
        _spec.code,
        name=_spec.route,
        path="" if _spec is ITEM_LIST else "/" + _spec.code.split(".")[1],
        permission=_spec.read,
    )
set_kind_page(ITEM_KIND, "/approvals/items")
record_slot(
    router,
    ITEM_KIND,
    name="approvals_item",
    path="/items/{record_id}",
    permission=READ,
)

set_route_page("approvals.runs", str(router.url_path_for("approvals_runs")))

__all__ = ["LISTS", "router"]
