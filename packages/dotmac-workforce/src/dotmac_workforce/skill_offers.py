"""Skills a finished course offers: learning says so through its declared point,
whoever keeps skills confirms. A course taken back takes back only what its own
confirmation gave."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.role_rights import active_with
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_workforce.models import SkillOffer, WorkerSkill, WorkforceSkill

WAITS = NoticeDeclaration(
    code="workforce.skill_offer_waits",
    label="Skills offered by courses wait to be confirmed",
    variables=("waiting",),
    audiences=("confirmer",),
    outside=(),
    sample={"waiting": "3"},
)
WAITS_TEXT = MessageText(
    WAITS.code,
    "Skills wait to be confirmed",
    "Skills offered by courses that wait to be confirmed: {waiting}.",
)


def _tell(db: Session, tenant_id: UUID) -> None:
    """Whoever confirms skills, once a day at most however many wait."""
    now = datetime.now(UTC)
    waiting = db.scalar(
        select(func.count())
        .select_from(SkillOffer)
        .where(SkillOffer.tenant_id == tenant_id, SkillOffer.status == "proposed")
    )
    raise_notice(
        db,
        tenant_id,
        WAITS.code,
        key=f"{WAITS.code}:{company_day(db, tenant_id, now)}",
        values={"waiting": str(waiting)},
        audiences={
            "confirmer": sorted(
                active_with(db, tenant_id, "workforce.skill_offer.change"), key=str
            )
        },
        now=now,
    )


def _blocked(why: str) -> ConflictError:
    return ConflictError(why, code="blocked")


def _of(db: Session, tenant_id: UUID, proof: UUID) -> SkillOffer | None:
    return db.scalar(
        select(SkillOffer)
        .where(SkillOffer.tenant_id == tenant_id, SkillOffer.proof == proof)
        .with_for_update()
    )


def choices(db: Session, tenant_id: UUID) -> list[tuple[UUID, str]]:
    return [
        (row.id, row.name)
        for row in db.execute(
            select(WorkforceSkill.id, WorkforceSkill.name)
            .where(
                WorkforceSkill.tenant_id == tenant_id,
                WorkforceSkill.ended_on.is_(None),
            )
            .order_by(WorkforceSkill.name)
        )
    ]


def earned(
    db: Session,
    tenant_id: UUID,
    person_id: UUID,
    skill_id: UUID,
    proof: UUID,
    course: str,
    on: date,
) -> None:
    found = _of(db, tenant_id, proof)
    if found is not None:
        # taken back and earned again; a decision made stands
        if found.status == "withdrawn":
            found.status, found.earned_on = "proposed", on
            db.flush()
            _tell(db, tenant_id)
        return
    skill = db.get(WorkforceSkill, skill_id)
    if skill is None or skill.tenant_id != tenant_id:
        return
    db.add(
        SkillOffer(
            tenant_id=tenant_id,
            worker_reference=str(person_id),
            skill_id=skill_id,
            proof=proof,
            course=course[:200],
            earned_on=on,
            status="proposed",
        )
    )
    db.flush()
    _tell(db, tenant_id)


def _held(db: Session, offer: SkillOffer) -> WorkerSkill | None:
    return db.scalar(
        select(WorkerSkill)
        .where(
            WorkerSkill.tenant_id == offer.tenant_id,
            WorkerSkill.worker_reference == offer.worker_reference,
            WorkerSkill.skill_id == offer.skill_id,
        )
        .with_for_update()
    )


def withdrawn(db: Session, tenant_id: UUID, proof: UUID) -> None:
    offer = _of(db, tenant_id, proof)
    if offer is None or offer.status in ("declined", "withdrawn"):
        return
    held = _held(db, offer) if offer.gave_skill_id else None
    if held is not None:
        others = db.scalars(
            select(SkillOffer)
            .where(
                SkillOffer.tenant_id == tenant_id,
                SkillOffer.worker_reference == offer.worker_reference,
                SkillOffer.skill_id == offer.skill_id,
                SkillOffer.id != offer.id,
            )
            .with_for_update()
        ).all()
        # what a course's confirmation set; a later look makes it theirs
        given = {
            row.confirmed_at for row in (offer, *others) if row.gave_skill_id == held.id
        }
        if held.verified_at in given:
            standing = next((o for o in others if o.status == "confirmed"), None)
            if standing is None:
                held.ended_on = company_day(db, tenant_id, datetime.now(UTC))
            else:
                # the other course still gives it, and takes it back in its turn
                standing.gave_skill_id = held.id
    offer.status = "withdrawn"
    db.flush()


def _proposed(ctx: ListContext, record_id: UUID | str) -> SkillOffer:
    offer = ctx.db.get(SkillOffer, UUID(str(record_id)), with_for_update=True)
    if offer is None or offer.tenant_id != ctx.tenant_id:
        raise _blocked("This record was not found.")
    if offer.status != "proposed":
        raise _blocked("This is decided already.")
    return offer


def confirm(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    offer = _proposed(ctx, record_id)
    level = values.get("proficiency")
    if level is None or not 1 <= int(level) <= 5:
        raise _blocked("A level is 1 to 5.")
    held = _held(ctx.db, offer)
    if held is None:
        held = WorkerSkill(
            tenant_id=ctx.tenant_id,
            worker_reference=offer.worker_reference,
            skill_id=offer.skill_id,
            proficiency=int(level),
            verified_at=ctx.now,
        )
        ctx.db.add(held)
        ctx.db.flush()
        offer.gave_skill_id = held.id
    elif held.ended_on is not None:
        held.proficiency, held.verified_at, held.ended_on = int(level), ctx.now, None
        offer.gave_skill_id = held.id
    # already held: nothing of it changes, so nothing is this course's to undo
    offer.status, offer.confirmed_at = "confirmed", ctx.now
    ctx.db.flush()


def decline(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    _proposed(ctx, record_id).status = "declined"
    ctx.db.flush()
