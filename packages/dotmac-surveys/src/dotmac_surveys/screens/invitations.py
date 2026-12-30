"""Who was asked, as records: sent when, answered or not, the score of a named
answer, and a new link for someone who asks again. The same list, narrowed to a
ticket, is the rating a ticket's page shows. Only whoever holds the surveys
right sees any of it."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.commands import DONE, Answer, Key
from dotmac_kernel.dataset_query import ColumnType, among, computed
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    action,
    choice,
    existing,
    kept,
    kind,
    moment,
    steps,
    text,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.list_of import FilterSpec
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, app_address
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_surveys.contracts import (
    InvitationStatus,
    InvitationUnavailable,
    SurveyUnavailable,
)
from dotmac_surveys.models import SurveyInvitation, SurveyResponse
from dotmac_surveys.sending import send_again
from dotmac_surveys.service import OPEN_SOURCE

_LINK_DIES = "can't be undone, because the earlier link no longer works"

_WORK = "surveys.work"
_REFUSED = T("surveys.refused.link", "No new link can be sent for this one.")
_LISTED = Use.LIST | Use.FILE

existing(
    SurveyInvitation,
    kind(
        "survey_invitation",
        "Survey invitation",
        read="surveys.read",
        change=_WORK,
        ends=kept("Who was asked and what came of it; it expires or is withdrawn."),
        lifecycle=steps(
            "status",
            start=InvitationStatus.PENDING.value,
            actions=(
                action(
                    "new_link",
                    "Send a new link",
                    right=_WORK,
                    from_states=(InvitationStatus.PENDING.value,),
                    undone_by=_LINK_DIES,
                ),
                # nobody presses these: they follow what happened (`service.step`)
                *(
                    action(
                        code,
                        label,
                        right=_WORK,
                        from_states=(InvitationStatus.PENDING.value,),
                        to=status.value,
                        follows=(cause,),
                        job_only=True,
                        undone_by=why,
                    )
                    for code, label, status, cause, why in (
                        (
                            "answered",
                            "Answered",
                            InvitationStatus.COMPLETED,
                            "response_received",
                            "can't be undone, because an answer is given once",
                        ),
                        (
                            "expired",
                            "Link ended",
                            InvitationStatus.EXPIRED,
                            "link_ended",
                            "can't be undone, because a new one is asked instead",
                        ),
                        (
                            "withdrawn",
                            "Withdrawn",
                            InvitationStatus.WITHDRAWN,
                            "subject_ended",
                            "can't be undone, because a new one is asked instead",
                        ),
                    )
                ),
            ),
            running=(InvitationStatus.PENDING.value,),
            # an imported rating arrives as it stood
            may_start=tuple(
                s.value for s in InvitationStatus if s is not InvitationStatus.PENDING
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="source_owner",
    ),
    source_owner=text("Asked because of", 120, uses=_LISTED),
    status=choice("Status", InvitationStatus, uses=_LISTED | Use.FILTER),
    created_at=moment("Sent", uses=_LISTED | Use.SORT),
    completed_at=moment("Answered", uses=_LISTED),
    expires_at=moment("Link ends", uses=_LISTED),
)


def _scores(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> Mapping[Any, Any]:
    """A named answer's score; an anonymous one is tied to nobody."""
    rows = db.execute(
        sa.select(SurveyResponse.invitation_id, SurveyResponse.rating).where(
            SurveyResponse.tenant_id == scope.tenant_id,
            SurveyResponse.invitation_id.in_(ids),
        )
    )
    return {found: score for found, score in rows if score is not None}


def _of_ticket(scope: Any, value: str) -> Any:
    return sa.select(SurveyInvitation.id).where(
        SurveyInvitation.tenant_id == scope.tenant_id,
        SurveyInvitation.subject_type == "ticket",
        SurveyInvitation.subject_id == str(UUID(value)),
    )


def _of_visit(scope: Any, value: str) -> Any:
    return sa.select(SurveyInvitation.id).where(
        SurveyInvitation.tenant_id == scope.tenant_id,
        SurveyInvitation.subject_type == "visit",
        SurveyInvitation.subject_id == str(UUID(value)),
    )


INVITATIONS = resource(
    SurveyInvitation,
    changes=False,
    # a press on an open link asked nobody: it is no invitation to anyone
    barred=lambda viewer: SurveyInvitation.source_owner != OPEN_SOURCE,
    refusals=(_REFUSED,),
    computed=(computed("score", "Score", _scores, type=ColumnType.INTEGER),),
    saved_filters=(among("ticket", _of_ticket), among("visit", _of_visit)),
    filter_words=(
        FilterSpec(
            "ticket",
            T("surveys.invitation.filter.ticket", "Ticket"),
            common=False,
            record="ticket",
        ),
        FilterSpec(
            "visit",
            T("surveys.invitation.filter.visit", "Visit"),
            common=False,
            record="visit",
        ),
    ),
)

#: Surveys owns the link to a ticket, so it declares it; the ticket knows nothing.
TICKET_RATING = RelationSpec(
    key="ratings",
    label=T("surveys.relation.ticket", "Rating"),
    of="ticket",
    list_code=INVITATIONS.data.code,
    filter="ticket",
    columns=("status", "score"),
)


def new_link(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str,
    day: date | None,
    values: Mapping[str, Any],
) -> Answer:
    if not app_address(ctx.db, ctx.tenant_id):
        raise ActionRefused(ADDRESS_NOT_SET)
    try:
        sent = send_again(
            ctx.db, tenant_id=ctx.tenant_id, invitation_id=record_id, at=ctx.now
        )
    except (InvitationUnavailable, SurveyUnavailable) as exc:
        raise ActionRefused(_REFUSED) from exc
    if not sent:
        raise ActionRefused(_REFUSED)
    return Answer(
        DONE, record_id, str(ctx.actor.id), ctx.now, InvitationStatus.PENDING.value
    )


#: The same on a visit's page: what a dispatcher with the surveys right sees.
VISIT_RATING = RelationSpec(
    key="visit_ratings",
    label=T("surveys.relation.visit", "Rating"),
    of="visit",
    list_code=INVITATIONS.data.code,
    filter="visit",
    columns=("status", "score"),
)


__all__ = ["INVITATIONS", "TICKET_RATING", "VISIT_RATING", "new_link"]
