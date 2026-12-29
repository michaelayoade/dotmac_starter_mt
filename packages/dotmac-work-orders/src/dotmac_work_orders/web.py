"""A visit's questionnaire, opened from the visit's page (D-1780).

The filling page is Forms' own and asks Forms' right. This says which
questionnaire a visit needs and what the answers are about."""

from __future__ import annotations

from typing import Final
from urllib.parse import urlencode
from uuid import UUID

from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.doctype_resource import asked_form, resource_named, staff_context
from dotmac_kernel.exceptions import NotFoundError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.records import RecordButton
from dotmac_kernel.web_deps import require_web_permission
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    WebPage,
    WebSurfaceContribution,
    qualified_route_name,
)
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from starlette.routing import NoMatchFound

from dotmac_work_orders.definitions import VISIT_CHANGE

_VISIT: Final = "work_orders.visit"
_TITLE: Final = LocalizedText("work_orders.questionnaire.page", "Visit questionnaire")
_BUTTON: Final = LocalizedText(
    "work_orders.button.answer_questionnaire", "Answer the questionnaire"
)

router = APIRouter(prefix="/visit-questionnaire", tags=["web"])


@router.get("", name="visit_questionnaire", response_model=None)
def visit_questionnaire(
    request: Request,
    visit: UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(require_tenant),
    party: Party = Depends(require_web_permission(VISIT_CHANGE)),
) -> RedirectResponse:
    item = resource_named(_VISIT)
    asked = asked_form(staff_context(db, tenant, party, item), item, visit)
    if asked is None:
        raise NotFoundError("This visit asks no questionnaire.")
    code, subject = asked.code, asked.subject
    facet = request.state.surface_context.facet
    name = qualified_route_name(facet, "forms", "fill", "fill")
    try:
        filling = request.url_for(name, code=code).path
    except NoMatchFound:
        raise NotFoundError("Questionnaires are not installed.") from None
    return RedirectResponse(
        f"{filling}?{urlencode({'about': subject})}", status_code=303
    )


def to_answer(ctx: ListContext, list_code: str, record_id: str) -> bool:
    """Whether this person can answer what still holds the visit."""
    if not ctx.can("forms.questionnaires.fill"):
        return False
    return asked_form(ctx, resource_named(_VISIT), UUID(record_id)) is not None


BUTTON: Final = RecordButton(
    key="answer_questionnaire",
    label=_BUTTON,
    of="visit",
    route="visit_questionnaire",
    permission=VISIT_CHANGE,
    param="visit",
    when=to_answer,
)

SURFACE: Final = WebSurfaceContribution(
    code="visit_questionnaire",
    facet="staff_admin",
    routers=(router,),
    pages=(WebPage("visit_questionnaire", _TITLE),),
    supported_ui_contract_versions=frozenset({1}),
)

WORDS: Final = (_TITLE, _BUTTON)

__all__ = ["BUTTON", "SURFACE", "WORDS", "to_answer"]
