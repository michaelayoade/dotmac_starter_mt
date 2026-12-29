"""Payment arrangements: agreed parts with dates.

Two commands and one follow-up, no screens. ``agree_arrangement`` puts what is
still owed on the named invoices into parts; ``end_arrangement`` cancels one.
``keep_arrangements`` runs after the money is followed: a paid one stops pausing
the warnings, and a part missed for longer than the allowed days ends it, or
leaves it, as the setting says. While one is kept, the subject's warnings pause
by a collection hold, which covers the whole account. What is owed is read
through the reader the caller hands in; whoever keeps invoices is not known here.

Lifting a hold re-arms the warnings, so it needs the application's timer
(``bind_collections_timer``). Without one nothing is agreed while pausing is on:
a pause that could not be lifted is never made.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid5

from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Tenant
from dotmac_kernel.money import Money
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy.orm import Session

from dotmac_collections import (
    ArrangementExposureV1,
    ArrangementLifecycleCommandV1,
    ArrangementStandingV1,
    CollectionHoldService,
    CollectionsTimer,
    InstallmentDraftV1,
    LiftCollectionHoldV1,
    PaymentArrangementDraftV1,
    PaymentArrangementService,
    PlaceCollectionHoldV1,
    PositionReadOk,
    ReceivablesReader,
    arrangements_of,
)
from dotmac_collections.settings import GRACE_DAYS, ON_MISSED, PAUSES_WARNINGS

#: The second check inside agreeing and cancelling: of a person who may do it
#: from a chasing case, whether he may make or end the parts themselves.
AGREE: Final = "collections.arrangement.agree_parts"
END: Final = "collections.arrangement.end_parts"


class ArrangementRefused(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


_timers: list[CollectionsTimer] = []


def bind_collections_timer(timer: CollectionsTimer | None) -> None:
    _timers.clear()
    if timer is not None:
        _timers.append(timer)


def can_arrange(db: Session, tenant_id: UUID) -> bool:
    """Whether an arrangement can be agreed here: what an action that makes one
    asks before it is offered."""
    return bool(_timers) or not resolve(db, PAUSES_WARNINGS, tenant_id=tenant_id)


@dataclass(frozen=True, slots=True)
class ArrangementPart:
    due: date
    amount: Decimal


def _require(ctx: ListContext, code: str) -> None:
    """The signed-in person's own right; what the caller says it holds is not
    read."""
    person: Any = signed_in_person(ctx.db)
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    if person is None or tenant is None or str(person.id) != ctx.actor_id:
        raise ArrangementRefused("not_allowed")
    if not authorize_party(ctx.db, tenant=tenant, party=person, code=code):
        raise ArrangementRefused("not_allowed")


def agree_arrangement(
    ctx: ListContext,
    *,
    arrangement_id: UUID,
    subject_ref: str,
    reader: ReceivablesReader,
    source_owner: str,
    exposure_refs: Sequence[str],
    parts: Sequence[ArrangementPart],
) -> UUID:
    """Agree what is still owed on the invoices in parts. The same id again
    changes nothing. The caller commits."""
    _require(ctx, AGREE)
    db, scope = ctx.db, TenantScope(ctx.tenant_id)
    pauses = resolve(db, PAUSES_WARNINGS, tenant_id=ctx.tenant_id)
    if pauses and not _timers:
        raise ArrangementRefused("collections_not_configured")
    if not exposure_refs or not parts:
        raise ArrangementRefused("nothing_to_arrange")
    today = company_day(db, ctx.tenant_id, ctx.now)
    if any(part.due < today or part.amount <= 0 for part in parts):
        raise ArrangementRefused("part_not_to_come")
    subject = subject_ref
    kept = arrangements_of(db, scope=scope, subject_ref=subject)
    if any(one.arrangement_id == arrangement_id for one in kept):
        return arrangement_id
    taken = {
        ref for one in kept if one.lifecycle == "accepted" for _, ref in one.exposures
    }
    exposures = []
    for ref in exposure_refs:
        if ref in taken:
            raise ArrangementRefused("already_arranged")
        read = reader.read(
            scope=scope, source_owner=source_owner, exposure_ref=ref, as_of=ctx.now
        )
        if not isinstance(read, PositionReadOk):
            raise ArrangementRefused("invoice_not_readable")
        seen = read.position
        if seen.subject_ref != subject:
            raise ArrangementRefused("another_account")
        if not seen.collectible_receivable.is_positive:
            raise ArrangementRefused("nothing_owed")
        exposures.append(
            ArrangementExposureV1(
                source_owner,
                ref,
                seen.source_version,
                seen.state_fingerprint,
                subject,
                seen.service_ref,
                seen.collectible_receivable,
            )
        )
    currency = exposures[0].admitted_amount.currency
    try:
        draft = PaymentArrangementDraftV1(
            arrangement_id,
            scope,
            subject,
            ctx.now,
            tuple(exposures),
            tuple(
                InstallmentDraftV1(
                    ordinal,
                    Money(part.amount, currency),
                    datetime.combine(part.due, time(12), tzinfo=UTC),
                )
                for ordinal, part in enumerate(parts, start=1)
            ),
        )
    except ValueError as error:
        # not one currency, dates not in order, or parts that do not add up
        raise ArrangementRefused("parts_do_not_match_what_is_owed") from error
    if PaymentArrangementService.propose(db, draft).replayed:
        return arrangement_id
    PaymentArrangementService.transition(
        db,
        command=ArrangementLifecycleCommandV1(
            uuid5(arrangement_id, "accepted"),
            f"arrangement.accepted:{arrangement_id}",
            scope,
            arrangement_id,
            "agreed",
            ctx.now,
        ),
        to_state="accepted",
    )
    if pauses:
        CollectionHoldService.place(
            db,
            PlaceCollectionHoldV1(
                uuid5(arrangement_id, "hold"),
                f"arrangement.hold:{arrangement_id}",
                scope,
                subject,
                _hold_ref(arrangement_id),
                "arrangement",
                _hold_ref(arrangement_id),
                ctx.actor_id,
                ctx.now,
            ),
        )
    return arrangement_id


def end_arrangement(
    ctx: ListContext, *, arrangement_id: UUID, subject_ref: str
) -> None:
    """Cancel an agreed arrangement; the warnings go on. The caller commits."""
    _require(ctx, END)
    _close(
        ctx.db,
        TenantScope(ctx.tenant_id),
        subject_ref,
        arrangement_id,
        "cancelled",
        ctx.actor_id,
        ctx.now,
    )


def keep_arrangements(
    db: Session,
    *,
    scope: TenantScope,
    subject_ref: str,
    actor_ref: str,
    at: datetime,
    end_missed: bool = True,
) -> int:
    """Lift the pause of paid arrangements and end those with a part missed for
    longer than allowed. Returns how many ended. ``end_missed`` False: only the
    paid ones are dealt with."""
    subject = subject_ref
    ended = 0
    for one in arrangements_of(db, scope=scope, subject_ref=subject):
        if one.lifecycle == "completed":
            _lift(db, scope, subject, one.arrangement_id, "paid", actor_ref, at)
        elif (
            end_missed
            and _missed(db, scope, one, at)
            and resolve(db, ON_MISSED, tenant_id=scope.tenant_id) == "end"
        ):
            _close(db, scope, subject, one.arrangement_id, "defaulted", actor_ref, at)
            ended += 1
    return ended


def _missed(
    db: Session, scope: TenantScope, one: ArrangementStandingV1, at: datetime
) -> bool:
    """Less is paid than the parts that are late by more than the allowed days."""
    grace = timedelta(days=resolve(db, GRACE_DAYS, tenant_id=scope.tenant_id))
    today = company_day(db, scope.tenant_id, at)
    total = sum((amount for _, amount in one.parts), Decimal())
    late = sum(
        (
            amount
            for due_at, amount in one.parts
            if company_day(db, scope.tenant_id, due_at) + grace < today
        ),
        Decimal(),
    )
    return total - one.remaining < late


def release_pause(
    db: Session,
    scope: TenantScope,
    subject_ref: str,
    arrangement_id: UUID,
    why: str,
    actor_ref: str,
    at: datetime,
) -> None:
    """The warnings go on again; the arrangement itself is not changed."""
    _lift(db, scope, subject_ref, arrangement_id, why, actor_ref, at)


def _hold_ref(arrangement_id: UUID) -> str:
    return f"arrangement:{arrangement_id}"


def _close(
    db: Session,
    scope: TenantScope,
    subject: str,
    arrangement_id: UUID,
    state: str,
    actor_ref: str,
    at: datetime,
) -> None:
    PaymentArrangementService.transition(
        db,
        command=ArrangementLifecycleCommandV1(
            uuid5(arrangement_id, state),
            f"arrangement.{state}:{arrangement_id}",
            scope,
            arrangement_id,
            "missed_part" if state == "defaulted" else "ended_by_staff",
            at,
        ),
        to_state=state,  # type: ignore[arg-type]
    )
    _lift(db, scope, subject, arrangement_id, state, actor_ref, at)


def _lift(
    db: Session,
    scope: TenantScope,
    subject: str,
    arrangement_id: UUID,
    why: str,
    actor_ref: str,
    at: datetime,
) -> None:
    if not _timers:
        return  # no pause is ever made without one
    CollectionHoldService.lift(
        db,
        LiftCollectionHoldV1(
            uuid5(arrangement_id, "lift"),
            f"arrangement.lift:{arrangement_id}",
            scope,
            subject,
            _hold_ref(arrangement_id),
            f"arrangement_{why}",
            _hold_ref(arrangement_id),
            actor_ref,
            at,
        ),
        _timers[0],
    )


__all__ = [
    "AGREE",
    "END",
    "ArrangementPart",
    "ArrangementRefused",
    "agree_arrangement",
    "bind_collections_timer",
    "can_arrange",
    "end_arrangement",
    "keep_arrangements",
    "release_pause",
]
