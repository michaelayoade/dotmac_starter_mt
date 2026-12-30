"""The exceptions page: each line asks the right of the check it comes from.

Who holds `accounting.exception.read` but not a line's right is told only how
many lines of that module there are: no amount, no name, no link. The rows have
no other road (no list, export or API), and nothing here repairs anything.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote

from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.deps import authorize_party, get_db, require_tenant
from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.lists import list_slot
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.permissions import UndeclaredPermissionError
from dotmac_kernel.records import RECORD_SLOT_ATTR
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    TemplatePackage,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting.models import MoneyException
from dotmac_accounting.nothing_booked import LIST as NOTHING_LIST
from dotmac_accounting.nothing_booked import ROUTE as NOTHING_ROUTE
from dotmac_accounting.solved_findings import LIST as SOLVED_LIST
from dotmac_accounting.solved_findings import ROUTE as SOLVED_ROUTE

READ: Final = "accounting.exception.read"
_SHOWN: Final = 500


def visible_lines(
    db: Session, tenant_id: Any, may: Callable[[str], bool]
) -> tuple[list[MoneyException], dict[str, int]]:
    """The lines this person may see, oldest first, and per module how many
    they may not."""
    rows = db.scalars(
        select(MoneyException)
        .where(MoneyException.tenant_id == tenant_id)
        .order_by(MoneyException.since, MoneyException.check_code)
    ).all()
    asked: dict[str, bool] = {}
    seen: list[MoneyException] = []
    hidden: Counter[str] = Counter()
    for row in rows:
        right = row.solver_right
        if right not in asked:
            asked[right] = may(right)
        if asked[right]:
            seen.append(row)
        else:
            hidden[row.owner] += 1
    return seen, dict(sorted(hidden.items()))


def _record_path(request: Request, kind: str, record_id: str) -> str:
    for route in iter_effective_routes(request.app.routes):
        endpoint = getattr(route.original, "endpoint", None)
        if getattr(endpoint, RECORD_SLOT_ATTR, None) == kind:
            if not isinstance(route.name, str):
                return ""
            key = quote(record_id, safe="")
            return str(request.url_for(route.name, record_id=key).path)
    return ""


router = APIRouter(prefix="/accounting", tags=["web"])
list_slot(
    router,
    SOLVED_LIST.code,
    name=SOLVED_ROUTE,
    path="/solved-findings",
    permission=SOLVED_LIST.read,
)
list_slot(
    router,
    NOTHING_LIST.code,
    name=NOTHING_ROUTE,
    path="/totals-with-nothing-to-book",
    permission=NOTHING_LIST.read,
)


@router.get("/money-exceptions", name="money_exceptions", response_model=None)
def money_exceptions_page(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(READ)),
) -> HTMLResponse:
    signed: Any = signed_in_person(db)

    def may(right: str) -> bool:
        if signed is None:
            return False
        try:
            return authorize_party(db, tenant=tenant, party=signed, code=right)
        except UndeclaredPermissionError:
            return False  # no such right here: nobody holds it

    seen, hidden = visible_lines(db, tenant.id, may)
    lines = [
        {
            "what": row.what,
            "module": row.owner,
            "since": row.since,
            "amount": row.amount,
            "solve": row.solve,
            "record": row.record_id,
            "href": _record_path(request, row.record_kind, row.record_id)
            if row.record_kind
            else "",
        }
        for row in seen[:_SHOWN]
    ]
    return render(
        request,
        "accounting/money_exceptions.html",
        {"lines": lines, "total": len(seen), "hidden": hidden},
    )


_TITLE: Final = LocalizedText("accounting.page.money_exceptions", "Money exceptions")

PAGE_SURFACE: Final = WebSurfaceContribution(
    code="checks",
    facet="staff_admin",
    routers=(router,),
    pages=(
        WebPage("money_exceptions", _TITLE),
        WebPage(SOLVED_ROUTE, SOLVED_LIST.title),
        WebPage(NOTHING_ROUTE, NOTHING_LIST.title),
    ),
    navigation=(
        WebNavItem(
            code="accounting.money_exceptions",
            region="primary",
            label=None,
            route_name="money_exceptions",
            order=290,
            required_any_permissions=(READ,),
        ),
    ),
    supported_ui_contract_versions=frozenset({1}),
    templates=TemplatePackage(
        namespace="accounting",
        root=Path(__file__).resolve().parent / "templates" / "accounting",
    ),
)

__all__ = ["PAGE_SURFACE", "visible_lines"]
