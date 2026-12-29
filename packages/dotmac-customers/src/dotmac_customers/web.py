"""The customer staff routes (surface ``staff`` on facet ``staff_admin``).

No page is written here: the list, its actions ("New customer" among them) and
the record page are declarations the shared routes draw. Every route names a
declared permission.
"""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.lists import list_slot
from dotmac_kernel.models import Party
from dotmac_kernel.page_addresses import set_kind_page
from dotmac_kernel.records import record_slot
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import qualified_route_name
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from starlette.routing import NoMatchFound

from dotmac_customers.lists import LIST_CODE
from dotmac_customers.presentation import CUSTOMER_KIND

__all__ = ["router"]

router = APIRouter(prefix="/customers", tags=["web"])

# The list page is the shared one: declared in ``lists`` and served by the kernel's
# list slot (the workspace draws it); this module writes no list handler.
list_slot(router, "customers.list", name="list", path="", permission="customers.read")


# The record page is the shared one: the customer is declared once (``records``)
# and the workspace draws its page and its Quick View from that declaration.
set_kind_page(CUSTOMER_KIND, "/customers")
record_slot(
    router,
    CUSTOMER_KIND,
    name="detail",
    path="/{record_id}",
    permission="customers.read",
)


@router.get("/{account_id}/edit", name="edit")
def customer_edit(
    request: Request,
    account_id: UUID,
    party: Party = Depends(require_web_permission("customers.manage")),
) -> RedirectResponse:
    """The old path of the edit form. The form is the declared "Edit" action
    (it carries the version it was opened at); this only leads there."""
    return RedirectResponse(
        url=_edit_form_path(request, str(account_id)), status_code=303
    )


def _edit_form_path(request: Request, account_id: str) -> str:
    """The workspace's form for the declared "Edit" action, or the customer's own
    page (which offers it) when no workspace is installed."""
    context = getattr(request.state, "surface_context", None)
    facet = getattr(context, "facet", "") or ""
    name = (
        qualified_route_name(facet, "staff_workspace", "staff", "list_form_record")
        if facet
        else "list_form_record"
    )
    try:
        return str(
            request.url_for(
                name, code=LIST_CODE, action="edit", record_id=account_id
            ).path
        )
    except NoMatchFound:
        return str(request.url_for("detail", record_id=account_id).path)
