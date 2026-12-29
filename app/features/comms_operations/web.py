"""Operator surface for delivery receipts (K-7).

`/admin/comms/receipts` shows what providers said about one address, and whether
the address is blocked. Blocked addresses are listed, and lifted, on the one
declared list of `dotmac-template-studio`; nothing here changes anything.

The address is typed into the lookup form. The permission is declared by this
feature (`feature.py`) and checked by the route.
"""

from __future__ import annotations

from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.features.comms_operations import service

router = APIRouter(prefix="/admin/comms", tags=["web"])

RECEIPTS_PATH = "/admin/comms/receipts"
#: Paths handed to the templates, so no template authors a facet prefix.
_URLS = {"receipts": RECEIPTS_PATH}


def _render_receipts(
    request: Request,
    db: Session,
    tenant: Tenant,
    *,
    channel: str,
    address: str,
) -> HTMLResponse:
    receipts: tuple[service.ReceiptRow, ...] = ()
    suppression = None
    if address:
        receipts = tuple(
            service.list_receipts(db, tenant.id, channel=channel, address=address)
        )
        suppression = service.get_suppression(
            db, tenant.id, channel=channel, address=address
        )
    return render(
        request,
        "admin/comms/receipts.html",
        {
            "active_nav": "comms",
            "page_title": "Delivery receipts",
            "channel": channel,
            "address": address,
            "receipts": receipts,
            "suppression": suppression,
            "urls": _URLS,
        },
    )


@router.get("/receipts", name="receipts")
def receipts_index(
    request: Request,
    channel: str = "email",
    address: str = "",
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission("comms_operations.receipts.read")),
) -> HTMLResponse:
    channel = channel.strip() or "email"
    address = address.strip()
    return _render_receipts(
        request,
        db,
        tenant,
        channel=channel,
        address=address,
    )
