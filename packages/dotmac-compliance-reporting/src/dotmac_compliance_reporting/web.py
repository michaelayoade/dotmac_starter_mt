"""The calendar page: what is due, until it is done. What is done to a duty or a
period is an action on its record or list (``duty_actions``)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Final
from uuid import UUID

from dotmac_kernel.deps import authorize_party, get_db, require_tenant
from dotmac_kernel.display import company_day
from dotmac_kernel.effective_routes import iter_effective_routes
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.page_addresses import set_route_page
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
from fastapi.responses import Response
from sqlalchemy.orm import Session

from dotmac_compliance_reporting import calendar, holders
from dotmac_compliance_reporting.coming import coming

READ: Final = "compliance_reporting.calendar.read"
DO: Final = "compliance_reporting.calendar.do"
MANAGE: Final = "compliance_reporting.calendar.manage"
PERIOD_KIND: Final = "duty_period"
#: The duty list, where a duty is added.
DUTIES_LIST: Final = "compliance_reporting_duties_list"
PAGE_TITLE: Final = LocalizedText("compliance_reporting.page.calendar", "Duties")
_TONES: Final = {"late": "negative", "soon": "warning", "on time": "neutral"}

router = APIRouter(prefix="/compliance", tags=["web"])


def _record(request: Request, record_id: UUID) -> str:
    """The period's own page, where it is closed or opened again. Empty in an
    app that draws no record pages."""
    for route in iter_effective_routes(request.app.routes):
        endpoint = getattr(route.original, "endpoint", None)
        if getattr(endpoint, RECORD_SLOT_ATTR, None) == PERIOD_KIND:
            assert isinstance(route.name, str)
            return str(request.url_for(route.name, record_id=str(record_id)).path)
    return ""


def _duties(request: Request) -> str:
    for route in iter_effective_routes(request.app.routes):
        name = route.name
        if isinstance(name, str) and name.endswith(f":{DUTIES_LIST}"):
            return str(request.url_for(name).path)
    return ""


@router.get("", name="calendar", response_model=None)
def calendar_page(
    request: Request,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(READ)),
) -> Response:
    today = company_day(db, tenant.id, datetime.now(UTC))
    # Periods and proofs are written by the schedule, never by looking.
    stopped = ""
    try:
        calendar.work_days(db, tenant.id)
    except ValueError as refused:  # a calendar that is not there
        stopped = str(refused)[:200]
    soon = calendar.soon_days(db, tenant.id)
    mine = bool(request.query_params.get("mine"))

    rows = []
    said = partial(company_day, db, tenant.id)
    for period, duty in calendar.open_periods(db, tenant_id=tenant.id):
        held = holders.holders(db, tenant.id, duty)
        if mine and party.id not in held:
            continue
        level = calendar.level(period, today=today, soon_days=soon)
        rate = period.rate_basis_points
        rows.append(
            {
                "text": f"{duty.title} ({duty.jurisdiction}), {period.period_start} "
                f"to {period.period_end}, due {period.due_on}"
                + (f", {Decimal(rate) / 100}%" if rate is not None else "")
                + (", nobody holds it" if not held else ""),
                "level": level,
                "tone": _TONES[level],
                "href": _record(request, period.id),
            }
        )
    may_manage = authorize_party(db, tenant=tenant, party=party, code=MANAGE)
    for period, duty in calendar.closed_periods(db, tenant_id=tenant.id):
        who = db.get(Party, period.closed_by_id) if period.closed_by_id else None
        by = who.display_name if who else "removed"
        if period.proof_source:
            by = "by itself"
        rows.append(
            {
                "text": f"{duty.title}, {period.period_start} to "
                f"{period.period_end}: {by}, "
                f"{said(period.closed_at):%Y-%m-%d}, "
                f"{period.proof}",
                "level": period.status.replace("_", " "),
                "tone": "positive",
                "href": _record(request, period.id),
            }
        )
    unheld = (
        [duty.title for duty in holders.unheld(db, tenant.id)] if may_manage else []
    )
    return render(
        request,
        "compliance_reporting/admin/compliance/calendar.html",
        {
            "active_nav": "compliance_reporting",
            "title": PAGE_TITLE.default,
            "rows": rows,
            "duties": _duties(request) if may_manage else "",
            "unheld": unheld,
            "coming": coming(
                db,
                tenant.id,
                today=today,
                party_id=party.id,
                holds=lambda code: authorize_party(
                    db, tenant=tenant, party=party, code=code
                ),
            ),
            "refused": stopped,
        },
    )


SURFACE: Final = WebSurfaceContribution(
    code="calendar",
    facet="staff_admin",
    routers=(router,),
    navigation=(
        WebNavItem(
            code="compliance_reporting.calendar",
            region="primary",
            label=None,
            route_name="calendar",
            order=62,
            required_any_permissions=(READ,),
        ),
    ),
    pages=(WebPage("calendar", PAGE_TITLE),),
    templates=TemplatePackage(
        namespace="compliance_reporting",
        root=Path(__file__).resolve().parent / "templates",
    ),
    supported_ui_contract_versions=frozenset({1}),
)

ROUTE_PAGE: Final = "compliance_reporting.calendar"
set_route_page(ROUTE_PAGE, str(router.url_path_for("calendar")))

__all__ = ["DO", "MANAGE", "PAGE_TITLE", "READ", "ROUTE_PAGE", "SURFACE"]
