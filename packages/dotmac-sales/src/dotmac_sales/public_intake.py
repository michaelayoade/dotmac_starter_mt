"""What a visitor sends through a public form becomes a lead enquiry.

Forms keeps the version that was opened and the consent words shown with it;
the enquiry refers to the submission that leads to them, and cuts nothing.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from functools import partial
from typing import Any, Final
from uuid import UUID

from dotmac_forms import (
    HAND_IN_POINT,
    FieldType,
    PublicHandIn,
    Question,
    Section,
)
from dotmac_kernel import channels
from dotmac_kernel.audit_record import set_audit_actor
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.display import company_day
from dotmac_kernel.record_follow_ups import follow_up
from dotmac_kernel.settings_resolver import resolve
from dotmac_party import PartyInvariantError
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_sales import consent_confirm, intake, plan_link, public_address
from dotmac_sales.intake import (
    Origin,
    capture_enquiry,
    heard_needed,
    normalised,
)
from dotmac_sales.models import LeadSource
from dotmac_sales.settings import (
    ASK_TO_CONFIRM_YES,
    PUBLIC_ASKS_HEARD,
    YES_ASKS_A_VISITOR,
)

_CODE = "sales_referral_code"
HEARD = "sales_heard"


def _heard_options(db: Session, tenant_id: UUID) -> tuple[tuple[str, str], ...]:
    """The lead sources marked for public forms, by their wording for visitors,
    and the campaigns running, where the company has the public form ask. No
    referrer is ever listed."""
    if not resolve(db, PUBLIC_ASKS_HEARD, tenant_id=tenant_id):
        return ()
    today = company_day(db, tenant_id, datetime.now(UTC))
    sources = db.execute(
        select(LeadSource.id, LeadSource.public_label)
        .where(
            LeadSource.tenant_id == tenant_id,
            LeadSource.public_label.is_not(None),
            LeadSource.public_label != "",
            or_(LeadSource.ends_on.is_(None), LeadSource.ends_on > today),
        )
        .order_by(LeadSource.public_label)
    ).all()
    options = [(f"source:{ref}", name) for ref, name in sources]
    for running in intake._asked(intake.RUNNING_CAMPAIGNS_POINT):
        options += [(f"campaign:{ref}", name) for ref, name in running(db, tenant_id)]
    return tuple(options)


def _asks(db: Session, tenant_id: UUID) -> tuple[Section, ...]:
    sections = public_address.asks(db, tenant_id)
    if options := _heard_options(db, tenant_id):
        question = Question(
            HEARD,
            "How did you hear of us?",
            FieldType.DROPDOWN,
            required=heard_needed(db, tenant_id),
            options=options,
        )
        sections = (*sections, Section("sales_heard", "About you", (question,)))
    if intake._asked(intake.REFERRAL_CAPTURE_POINT):
        question = Question(_CODE, "Referral code, if you have one")
        sections = (*sections, Section("sales_referral", "Referral", (question,)))
    return sections


def _take(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    submission_id: UUID,
    form_name: str,
    answers: Mapping[str, str],
    consent: str,
    received_at: datetime,
    may_message: bool = True,
    yes_for: tuple[str, ...] | None = None,
) -> None:
    # the history names the form, never a colleague
    set_audit_actor(
        db,
        actor_type="system",
        actor_id=str(actor),
        actor_label=form_name,
        tenant_id=tenant_id,
    )
    # only what was offered counts: the field is the visitor's to change
    given = answers.get(HEARD, "")
    if given and given not in {v for v, _ in _heard_options(db, tenant_id)}:
        given = ""
    kind, _, ref = given.partition(":")
    capture_enquiry(
        db,
        tenant_id=tenant_id,
        actor=actor,
        actor_type="system",
        enquiry_id=submission_id,
        name=answers.get("name", ""),
        email=answers.get("email", ""),
        phone=answers.get("phone", ""),
        message=answers.get("message", ""),
        method="form",
        source_kind=form_name[:120],
        source_ref=str(submission_id),
        consent_how=f"public-form:{submission_id}" if consent else "",
        received_at=received_at,
        may_ask_yes=may_message,
        consent_channels=yes_for,
        heard_source_id=UUID(ref) if kind == "source" else None,
        heard_campaign_id=UUID(ref) if kind == "campaign" else None,
        referral_code=answers.get(_CODE, ""),
        address=public_address.heard(db, tenant_id, answers),
        # what the link carried, where the public page hands it on
        origin=Origin(
            answers.get("campaign_code", ""),
            answers.get("advert_ref", ""),
            answers.get("page_ref", ""),
        ),
    )
    follow_up(
        db,
        tenant_id,
        "sales.plan_choice",
        partial(plan_link.offer_link, db, tenant_id, submission_id),
        record_id=submission_id,
    )


_NEEDS: Final = (
    "A form for a lead asks for a name, and an e-mail address or a phone number."
)


def _refuses(answers: Mapping[str, str]) -> str:
    """Why an enquiry can't be made of these answers: the rule
    ``capture_enquiry`` holds them to."""
    typed = [
        (channel, answers.get(channel, "").strip()) for channel in ("email", "phone")
    ]
    if not answers.get("name", "").strip() or not any(value for _, value in typed):
        return "Give your name, and an e-mail address or a phone number."
    for channel, value in typed:
        try:
            if value:
                normalised(channel, value)
        except PartyInvariantError:
            what = "e-mail address" if channel == "email" else "phone number"
            return f"Check the {what}."
    return ""


def _messages_a_day(db: Session, tenant_id: UUID) -> int:
    return int(resolve(db, YES_ASKS_A_VISITOR, tenant_id=tenant_id))


def _yes_per_channel(db: Session, tenant_id: UUID, channel: channels.Channel) -> bool:
    """A number typed on the public form counts only by the link sent to it, so
    its box is shown only while the company has the asking on, and only for a
    channel such a link exists for."""
    if channel.address != channels.PHONE:
        return True
    code = f"sales.confirm_yes_{channel.code}"
    return (
        any(one.code == code for one in consent_confirm.PURPOSES)
        and bool(intake.YES_ASKED)
        and bool(resolve(db, ASK_TO_CONFIRM_YES, tenant_id=tenant_id))
    )


LEAD_HAND_IN = PublicHandIn(
    "lead",
    "A lead",
    _take,
    asks=_asks,
    asks_point=public_address.asks_point,
    answered=public_address.answered,
    answers_a_day=public_address.answers_a_day,
    more=public_address.tell_me,
    messages_a_day=_messages_a_day,
    needs=(("name",), ("email", "phone")),
    needs_said=_NEEDS,
    refuses=_refuses,
    yes_per_channel=_yes_per_channel,
)


def with_public_forms(declared: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **declared,
        "dependencies": (*declared.get("dependencies", ()), "forms"),
        "contributions": (
            *declared.get("contributions", ()),
            Contribution(HAND_IN_POINT, LEAD_HAND_IN),
        ),
    }
