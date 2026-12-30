"""A survey's open link, by the kernel's access links without a code: it shows
the survey's name, and its one button gives the visitor a one-time answer link.
Nothing about the visitor is asked or kept. Whoever has the link can answer,
and can answer again."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.access_links import (
    LinkAct,
    LinkDone,
    LinkError,
    LinkPurpose,
    LinkRefused,
    end_links,
    make_link,
)
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.outside_switches import link_open
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, app_address
from dotmac_kernel.record_actions import ShownOnce, give
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy.orm import Session

from dotmac_surveys.contracts import (
    InvitationRequest,
    SurveyStatus,
    SurveyUnavailable,
)
from dotmac_surveys.models import Survey
from dotmac_surveys.service import OPEN_SOURCE, issue_invitation

PURPOSE: Final = "surveys.open"
_NOT_NOW = T("surveys.open.closed", "This survey takes no answers now.")
REFUSED: Final = {
    "address": T(
        "surveys.refused.open_address", "Set the application's address first."
    ),
    "link": T("surveys.refused.open_link", "A link can't be made."),
    "off": T(
        "surveys.refused.open_link_off",
        "Open survey links are switched off under 'What people outside can do'.",
    ),
}


def _open_survey(db: Session, tenant_id: UUID, survey_id: UUID) -> Survey | None:
    row = db.get(Survey, survey_id)
    if (
        row is None
        or row.tenant_id != tenant_id
        or row.purpose != "survey"
        or row.status != SurveyStatus.ACTIVE.value
        or (row.expires_at is not None and row.expires_at <= datetime.now(UTC))
    ):
        return None
    return row


def _show(db: Session, tenant_id: UUID, survey_id: UUID) -> Mapping[str, Any] | None:
    row = _open_survey(db, tenant_id, survey_id)
    if row is None:
        return None
    return {"name": row.name, "description": row.description or ""}


def _begin(
    db: Session, tenant_id: UUID, survey_id: UUID, given: Mapping[str, str]
) -> LinkDone:
    if _open_survey(db, tenant_id, survey_id) is None:
        raise LinkRefused(_NOT_NOW)
    once = uuid4().hex
    try:
        issued = issue_invitation(
            db,
            tenant_id=tenant_id,
            request=InvitationRequest(
                survey_id=survey_id,
                # nobody: a reference of its own for this one answer
                recipient_ref=f"open:{once}",
                source_owner=OPEN_SOURCE,
                source_event_id=once,
            ),
            issued_at=datetime.now(UTC),
        )
    except SurveyUnavailable:
        raise LinkRefused(_NOT_NOW) from None
    return LinkDone(_NOT_NOW, go_to=f"/survey#{issued.token}")


OPEN: Final = LinkPurpose(
    code=PURPOSE,
    title=T("surveys.open.title", "Open survey link"),
    right="surveys.work",
    kind="survey",
    fields=("name", "description"),
    show=_show,
    code_asked=False,
    act=LinkAct(T("surveys.open.answer", "Answer"), _begin),
    days=30,
)


def make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A new open link, shown once to who made it."""
    base = app_address(ctx.db, ctx.tenant_id)
    if not base:
        raise ActionRefused(ADDRESS_NOT_SET)
    if not link_open(ctx.db, ctx.tenant_id, OPEN):
        raise ActionRefused(REFUSED["off"])
    if _open_survey(ctx.db, ctx.tenant_id, record_id) is None:
        raise ActionRefused(REFUSED["link"])

    def shown() -> ShownOnce:
        try:
            path = make_link(
                ctx.db,
                tenant_id=ctx.tenant_id,
                purpose=PURPOSE,
                record_id=record_id,
                by=ctx.actor.id,
            )
        except LinkError:
            raise ActionRefused(REFUSED["link"]) from None
        return ShownOnce("Open link", base + path)

    give("open_link", shown)


def end(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Every open link of this survey stops working."""
    row = ctx.db.get(Survey, record_id, with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(REFUSED["link"])
    end_links(ctx.db, tenant_id=ctx.tenant_id, purpose=PURPOSE, record_id=record_id)


__all__ = ["OPEN", "OPEN_SOURCE", "PURPOSE", "REFUSED", "end", "make"]
