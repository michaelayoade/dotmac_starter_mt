"""Asking by mail: when a ticket is closed, at most once per person in the
period, and never someone who opted out.

The opt-out is the kernel's one consent list: the category ``survey`` is mail
that is not necessary, so an unsubscribe from any such mail covers it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import rating_road
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.consent import (
    register_marketing_categories,
    suppress,
    suppression_reason,
)
from dotmac_kernel.contributions import partner
from dotmac_kernel.delivery import DeliveryDeferred
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.delivery_models import CommunicationDispatch
from dotmac_kernel.models import Party
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, app_address
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_surveys.contracts import (
    AskRating,
    InvitationRequest,
    InvitationStatus,
    RatingFacts,
    RatingSubject,
    SurveyUnavailable,
)
from dotmac_surveys.limits import (
    LINK_DAYS,
    RATING_AFTER_CONVERSATION,
    RATING_AFTER_VISIT,
    RATING_MAIL,
    SEND_GAP_DAYS,
)
from dotmac_surveys.models import Survey, SurveyInvitation
from dotmac_surveys.rating_reads import rating_for
from dotmac_surveys.rating_settings_read import read_rating_settings
from dotmac_surveys.ratings import (
    ask_rating,
    issue_rating_link,
    rated_lately,
    token_digest,
    withdraw_rating,
)
from dotmac_surveys.service import issue_invitation, renew_invitation

CATEGORY = "survey"
TICKET_CLOSED = "ticket_closed"
#: ``(db, tenant_id, party_id) -> str | None``, from ``party_link``.
ADDRESSES: Final = "surveys.addresses"
#: ``(db, tenant_id, ticket_id) -> (occasion, party_id) | None``, from
#: ``tickets_link``. The closing event is one occasion, asked about once.
CLOSED_TICKET: Final = "surveys.closed_ticket"
#: ``(db, tenant_id, visit_id) -> (finished_at, party_id, number) | None``, from
#: ``visits_link``.
DONE_VISIT: Final = "surveys.done_visit"
register_marketing_categories(CATEGORY)
rating_road.bind_scale(lambda db, tenant: read_rating_settings(db, tenant).scale)


def email_of(db: Session, tenant_id: UUID, recipient_ref: str) -> str:
    """The person's address: from their contacts where Party is there, else the
    one they sign in with; empty when unknown."""
    try:
        party_id = UUID(recipient_ref)
    except ValueError:
        return ""
    contacts = partner(ADDRESSES)
    value = None if contacts is None else contacts(db, tenant_id, party_id)
    if value:
        return str(value)
    # a person of the staff is reached at the address they sign in with
    own = db.scalar(
        select(Party.email).where(
            Party.tenant_id == tenant_id,
            Party.id == party_id,
            Party.is_active.is_(True),
        )
    )
    if own and not own.strip().lower().endswith((".local", ".invalid")):
        return str(own)
    return ""


def stop_asking(
    db: Session, tenant_id: UUID, invitation_id: UUID, recipient_ref: str
) -> bool:
    """Stop the channel and address the link went to, and the person's e-mail.
    False: none is known, so nothing is kept and nothing may be promised."""
    places = {
        (channel, address)
        for channel, address in db.execute(
            select(CommunicationDispatch.channel, CommunicationDispatch.address).where(
                CommunicationDispatch.tenant_id == tenant_id,
                or_(
                    CommunicationDispatch.idempotency_key.like(
                        f"rating:{invitation_id}:%"
                    ),
                    CommunicationDispatch.idempotency_key.like(
                        f"survey:{invitation_id}%"
                    ),
                ),
            )
        )
        if address
    }
    email = email_of(db, tenant_id, recipient_ref)
    if email:
        places.add(("email", email))
    for channel, address in sorted(places):
        suppress(db, tenant_id, channel=channel, address=address, reason="unsubscribe")
    return bool(places)


def _mail(
    db: Session,
    tenant_id: UUID,
    survey: Survey,
    key: str,
    address: str,
    token: str,
    until: datetime,
    *,
    page: str = "survey",
    channel: str = "email",
    connection: UUID | None = None,
) -> None:
    base = app_address(db, tenant_id)
    if not base:
        raise RuntimeError(ADDRESS_NOT_SET.default)
    create_dispatch(
        db,
        tenant_id,
        idempotency_key=key,
        on_conflict="return_existing",
        channel=channel,
        connection_id=connection,
        category=CATEGORY,
        address=address,
        template_provenance=f"surveys:{page}",
        subject=survey.name,
        text=f"{survey.name}\n\n{base}/{page}#{{secret}}",
        secret=token,
        secret_until=until,
    )


def ask_person(
    db: Session,
    *,
    tenant_id: UUID,
    survey: Survey,
    party_id: UUID,
    source: str,
    event: str,
    at: datetime,
) -> bool:
    """One invitation by mail, unless opted out or asked within the period."""
    if not app_address(db, tenant_id):
        return False
    address = email_of(db, tenant_id, str(party_id))
    if not address or suppression_reason(
        db, tenant_id, channel="email", address=address, category=CATEGORY
    ):
        return False
    gap = int(resolve(db, SEND_GAP_DAYS, tenant_id=tenant_id))
    if gap and db.scalar(
        select(SurveyInvitation.id)
        .where(
            SurveyInvitation.tenant_id == tenant_id,
            SurveyInvitation.recipient_ref == str(party_id),
            SurveyInvitation.subject_type.is_(None),
            SurveyInvitation.created_at > at - timedelta(days=gap),
        )
        .limit(1)
    ):
        return False
    try:
        issued = issue_invitation(
            db,
            tenant_id=tenant_id,
            request=InvitationRequest(
                survey_id=survey.id,
                recipient_ref=str(party_id),
                source_owner=source,
                source_event_id=event,
            ),
            issued_at=at,
        )
    except SurveyUnavailable:
        return False
    if issued.replayed:
        return False
    _mail(
        db,
        tenant_id,
        survey,
        f"survey:{issued.invitation.id}",
        address,
        issued.token,
        issued.invitation.expires_at,
    )
    return True


def send_again(
    db: Session, *, tenant_id: UUID, invitation_id: UUID, at: datetime
) -> bool:
    """A new link by mail; the old one stops working."""
    if not app_address(db, tenant_id):
        return False
    held = db.get(SurveyInvitation, invitation_id)
    if (
        held is not None
        and held.tenant_id == tenant_id
        and held.subject_type is not None
        and held.subject_id is not None
    ):
        subject = RatingSubject(held.subject_type, held.subject_id)
        return send_rating(db, tenant_id=tenant_id, subject=subject, at=at, again=True)
    issued = renew_invitation(
        db, tenant_id=tenant_id, invitation_id=invitation_id, at=at
    )
    address = email_of(db, tenant_id, issued.invitation.recipient_ref)
    survey = db.get(Survey, issued.invitation.survey_id)
    if not address or survey is None:
        return False
    _mail(
        db,
        tenant_id,
        survey,
        f"survey:{issued.invitation.id}:{issued.invitation.token_digest[:16]}",
        address,
        issued.token,
        issued.invitation.expires_at,
    )
    return True


def rating_requested(event: Any, db: Session) -> None:
    """The relay's handler for a new rating request."""
    if event.payload["subject_type"] not in ("conversation", "visit") and not resolve(
        db, RATING_MAIL, tenant_id=event.tenant_id
    ):
        return
    if not app_address(db, event.tenant_id):
        # waits without using up a try; the relay gives up loudly in the end
        raise DeliveryDeferred(ADDRESS_NOT_SET.default, retry_after=900)
    send_rating(
        db,
        tenant_id=event.tenant_id,
        subject=RatingSubject(
            str(event.payload["subject_type"]), str(event.payload["subject_id"])
        ),
        at=datetime.now(UTC),
    )


def send_rating(
    db: Session,
    *,
    tenant_id: UUID,
    subject: RatingSubject,
    at: datetime,
    again: bool = False,
) -> bool:
    """Mail the link of the subject's waiting rating request; a new link ends
    the older. False when nothing waits or the person can't or won't be mailed."""
    if not app_address(db, tenant_id):
        return False
    row = db.scalar(
        select(SurveyInvitation)
        .where(
            SurveyInvitation.tenant_id == tenant_id,
            SurveyInvitation.subject_type == subject.subject_type,
            SurveyInvitation.subject_id == subject.subject_id,
            SurveyInvitation.status == InvitationStatus.PENDING.value,
        )
        .order_by(SurveyInvitation.created_at.desc())
        .limit(1)
    )
    if row is None or (row.token_digest is not None and not again):
        return False  # by itself, a request is mailed once
    owner = rating_road.of(subject.subject_type)
    if owner is not None and owner.done is not None:
        if owner.done(db, tenant_id, subject.subject_id):
            withdraw_rating(
                db,
                scope=TenantScope(tenant_id),
                subject_type=subject.subject_type,
                subject_id=subject.subject_id,
                at=at,
            )
            return False
    road = None if owner is None else owner.road(db, tenant_id, subject.subject_id)
    if road is None and owner is not None and owner.only_road:
        return False
    channel, address, connection = road or ("email", "", None)
    if road is None:
        address = email_of(db, tenant_id, row.recipient_ref)
    if not address or suppression_reason(
        db, tenant_id, channel=channel, address=address, category=CATEGORY
    ):
        return False
    token = issue_rating_link(db, scope=TenantScope(tenant_id), subject=subject, at=at)
    survey = db.get(Survey, row.survey_id)
    if token is None or survey is None:
        return False
    days = int(resolve(db, LINK_DAYS, tenant_id=tenant_id))
    _mail(
        db,
        tenant_id,
        survey,
        f"rating:{row.id}:{token_digest(token)[:16]}",
        address,
        token,
        row.expires_at or at + timedelta(days=days),
        page="rating",
        channel=channel,
        connection=connection,
    )
    return True


def conversation_resolved(event: Any, db: Session) -> None:
    """The relay's handler for a conversation that is over: ask once, where the
    switches say so."""
    tenant_id = event.tenant_id
    if not resolve(db, RATING_AFTER_CONVERSATION, tenant_id=tenant_id):
        return
    said = event.payload
    at = datetime.fromisoformat(str(said["at"]))
    scope = TenantScope(tenant_id)
    subject = RatingSubject("conversation", str(said["conversation_id"]))
    # once a round: the moment it was resolved names the round
    cycle = str(said["at"])
    latest = rating_for(db, scope=scope, subject=subject)
    if latest is not None and latest.cycle_key == cycle:
        return
    if rated_lately(db, tenant_id, str(said["customer_ref"]), at):
        return  # an earlier round's link stays as it is
    withdraw_rating(
        db,
        scope=scope,
        subject_type=subject.subject_type,
        subject_id=subject.subject_id,
        at=at,
    )
    ask_rating(
        db,
        scope=scope,
        command=AskRating(
            subject=subject,
            cycle_key=cycle,
            at=at,
            finished_at=at,
            facts=RatingFacts(
                customer_ref=str(said["customer_ref"]),
                team_id=UUID(said["team_id"]) if said["team_id"] else None,
                team_label=str(said["team_label"]) or None,
                asked_via=str(said["channel"]),
            ),
        ),
    )


def conversation_ticketed(event: Any, db: Session) -> None:
    """The relay's handler for a conversation a ticket took: the ticket asks."""
    said = event.payload
    withdraw_rating(
        db,
        scope=TenantScope(event.tenant_id),
        subject_type="conversation",
        subject_id=str(said["conversation_id"]),
        at=datetime.fromisoformat(str(said["at"])),
    )


def visit_done(event: Any, db: Session) -> None:
    """The relay's handler for a finished visit: its customer is asked once,
    where the switch says so."""
    tenant_id = event.tenant_id
    if not resolve(db, RATING_AFTER_VISIT, tenant_id=tenant_id):
        return
    asked_about = partner(DONE_VISIT)
    visit_id = UUID(str(event.payload["visit_id"]))
    found = None if asked_about is None else asked_about(db, tenant_id, visit_id)
    if found is None:
        return
    finished_at, party_id, number = found
    scope = TenantScope(tenant_id)
    subject = RatingSubject("visit", str(visit_id))
    if rating_for(db, scope=scope, subject=subject) is not None:
        return  # done again after a correction: the customer was asked
    ask_rating(
        db,
        scope=scope,
        command=AskRating(
            subject=subject,
            cycle_key=finished_at.isoformat(),
            at=datetime.now(UTC),
            finished_at=finished_at,
            # no rated person: ratings never add up to a score of somebody
            facts=RatingFacts(customer_ref=str(party_id), subject_label=number),
        ),
    )


def ticket_moved(event: Any, db: Session) -> None:
    """The relay's handler for a ticket's status change."""
    if event.payload.get("to") != "closed":
        return
    tenant_id = event.tenant_id
    asked_about = partner(CLOSED_TICKET)
    found = (
        None
        if asked_about is None
        else asked_about(db, tenant_id, UUID(str(event.payload["ticket_id"])))
    )
    if found is None:
        return
    occasion, party_id = found
    surveys = db.scalars(
        select(Survey).where(
            Survey.tenant_id == tenant_id,
            Survey.send_when == TICKET_CLOSED,
            Survey.purpose == "survey",
            Survey.status == "active",
        )
    ).all()
    if surveys and not app_address(db, tenant_id):
        # waits without using up a try, as a rating request does
        raise DeliveryDeferred(ADDRESS_NOT_SET.default, retry_after=900)
    for survey in surveys:
        # one survey per closing: the period stops the next one
        if ask_person(
            db,
            tenant_id=tenant_id,
            survey=survey,
            party_id=party_id,
            source="ticketing",
            event=occasion,
            at=datetime.now(UTC),
        ):
            return


__all__ = [
    "CATEGORY",
    "TICKET_CLOSED",
    "ask_person",
    "email_of",
    "send_again",
    "rating_requested",
    "send_rating",
    "stop_asking",
    "ticket_moved",
    "visit_done",
]
