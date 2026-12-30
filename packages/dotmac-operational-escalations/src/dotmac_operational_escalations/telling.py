"""Telling of cases that wait: each level once it is reached, and the highest
again until somebody says "I have it", at most as often as the policy says.
Taking ends the repeats, not the clock: a later level is still told. Hours are
working hours of the company's calendar. The notice names the case's number, how
late it is and where it is, nothing else; opening takes the person's own right."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import hold_road
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_zone
from dotmac_kernel.errors import DomainError
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.models import Party
from dotmac_kernel.page_addresses import NoticePage
from dotmac_kernel.person_now import holders
from dotmac_kernel.work_calendar import calendar_for
from dotmac_template_studio import NoticeType, raise_notice
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_operational_escalations.cases import (
    Case,
    case_of,
    clock_of,
    later_after_taken,
)
from dotmac_operational_escalations.contracts import (
    LIVE_STATUSES,
    EscalationStatus,
    Level,
    SettleEscalation,
)
from dotmac_operational_escalations.models import (
    EscalationInstance,
    EscalationPolicy,
    EscalationPolicyVersion,
)
from dotmac_operational_escalations.service import acknowledge_escalation

_LOG: Final = logging.getLogger(__name__)
#: Who is told of older cases: whoever manages the policies.
MANAGE_RIGHT: Final = "operational_escalations.policies.manage"


def have_it(
    db: Session,
    tenant_id: UUID,
    subject_type: str,
    reference: str,
    actor_id: UUID,
    at: datetime,
) -> int:
    """Somebody has the case: every reminder of it still repeating stops."""
    waiting = db.scalars(
        select(EscalationInstance.id).where(
            EscalationInstance.tenant_id == tenant_id,
            EscalationInstance.subject_type == subject_type,
            EscalationInstance.subject_reference == reference,
            EscalationInstance.status == EscalationStatus.OPEN,
        )
    ).all()
    for escalation in waiting:
        acknowledge_escalation(
            db,
            scope=TenantScope(tenant_id),
            command=SettleEscalation(escalation, str(actor_id), at=at),
        )
    return len(waiting)


def waiting_on(
    db: Session, tenant_id: UUID, subject_type: str, references: Sequence[str]
) -> set[str]:
    """Those of the cases that somebody was told of and nobody has yet."""
    return set(
        db.scalars(
            select(EscalationInstance.subject_reference).where(
                EscalationInstance.tenant_id == tenant_id,
                EscalationInstance.subject_type == subject_type,
                EscalationInstance.subject_reference.in_(list(references)),
                EscalationInstance.status == EscalationStatus.OPEN,
                EscalationInstance.told_level > 0,
            )
        )
    )


hold_road.bind(have_it, waiting_on)


def _over(db: Session, tenant_id: UUID, key: str) -> str | None:
    row = db.get(EscalationInstance, UUID(key.split(":")[1]))
    if row is None or row.tenant_id != tenant_id:
        return "gone"
    return None if row.status in LIVE_STATUSES else "over"


LATE: Final = NoticeType(
    code="operational_escalations.late",
    label="A case nobody has taken",
    variables=("number", "late", "held", "link"),
    sample={"number": "T-0001", "late": "4", "held": "", "link": "/tickets/1"},
    audiences=("person",),
    outside=(),
    else_right="operational_escalations.escalation.change",
    channels=("screen", "email"),
    needs_link=False,
    still_valid=_over,
)


LATE_SERIOUS: Final = NoticeType(
    code="operational_escalations.late_serious",
    label="A serious case nobody has taken",
    variables=LATE.variables,
    sample=LATE.sample,
    audiences=LATE.audiences,
    outside=(),
    else_right="operational_escalations.escalation.change",
    channels=LATE.channels,
    needs_link=False,
    still_valid=_over,
    no_quiet_hours=True,
)
#: What is sent until the company writes its own, on the template page.
TEXTS: Final = tuple(
    MessageText(
        notice.code,
        "{number} is waiting",
        "{number} has waited {late} hours. {held}\n{link}",
        channel,
    )
    for notice in (LATE, LATE_SERIOUS)
    for channel in notice.channels
)


def _held(db: Session, tenant_id: UUID, row: EscalationInstance) -> str:
    """Who has it and since when; "" while nobody has."""
    if row.status != EscalationStatus.ACKNOWLEDGED or row.acknowledged_at is None:
        return ""
    name = db.scalar(
        select(Party.display_name).where(
            Party.tenant_id == tenant_id,
            Party.id == UUID(str(row.acknowledged_by_reference)),
        )
    )
    since = _aware(row.acknowledged_at).astimezone(company_zone(db, tenant_id))
    return f"{name or 'Somebody'} has had it since {since:%d %b %H:%M}."


def levels_of(version: EscalationPolicyVersion) -> list[Level]:
    """The policy's levels, or the start: who has it when the policy's waiting
    time is over, and their leader after as long again."""
    stored = [
        Level(int(one["after_hours"]), tuple(one["roles"]), tuple(one["people"]))
        for one in version.levels or ()
    ]
    if stored:
        return stored
    seconds = version.unresolved_after_seconds or version.unowned_after_seconds or 0
    first = -(-seconds // 3600)
    roles = sorted(
        {role for rule in version.channel_rules or () for role in rule.get("roles", ())}
    )
    return [Level(first, tuple(roles)), Level(first + max(first, 1))]


def _who(number: int, level: Level, case: Case) -> dict[str, Any]:
    if level.roles or level.people:
        people, groups, roles = [UUID(p) for p in level.people], (), level.roles
    elif number == 1 and case.people:
        people, groups, roles = list(case.people), (), ()
    elif number == 1:
        people, groups, roles = list(case.team_people), case.team, case.team_roles
    else:
        people, groups, roles = [], case.leaders, ()
    return {
        "audiences": {"person": people},
        "groups": list(groups),
        "roles": list(roles),
    }


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


OLDER: Final = NoticeType(
    code="operational_escalations.older",
    label="Cases already waiting when a policy went on",
    variables=("count", "policy"),
    sample={"count": "12", "policy": "Ticket: created"},
    audiences=("person",),
    outside=(),
    channels=("screen", "email"),
    needs_link=False,
)
OLDER_TEXTS: Final = tuple(
    MessageText(
        OLDER.code,
        "{count} cases were already waiting",
        "{count} cases were already waiting under {policy} when it went on. They "
        "are not told one by one; see the escalation list.",
        channel,
    )
    for channel in OLDER.channels
)


class _Hours:
    """Hours between two moments, by the policy's clock."""

    def __init__(self, db: Session, tenant_id: UUID) -> None:
        self.calendar = calendar_for(db, tenant_id)

    def between(
        self, row: EscalationInstance, version: Any, since: datetime, now: datetime
    ) -> float:
        if clock_of(row.subject_type, version.clock) == "always":
            return (now - _aware(since)) / timedelta(hours=1)
        return self.calendar.hours_between(_aware(since), now)


def _one(
    db: Session,
    tenant_id: UUID,
    row: EscalationInstance,
    version: Any,
    hours: _Hours,
    now: datetime,
) -> str:
    """Tell of one case where it is due: "told", "nobody" or "" (nothing due)."""
    case = case_of(db, tenant_id, row.subject_type, row.subject_reference)
    if case is None or not case.open:
        return ""
    if row.status == EscalationStatus.ACKNOWLEDGED and not later_after_taken(
        row.subject_type, version.after_taken
    ):
        return ""
    levels = levels_of(version)
    late = hours.between(row, version, row.raised_at, now)
    due = sum(1 for level in levels if late >= level.after_hours)
    if not due:
        return ""
    if due > row.told_level:
        numbers = range(row.told_level + 1, due + 1)
    elif (
        row.status == EscalationStatus.OPEN
        and row.told_at
        and hours.between(row, version, row.told_at, now) >= version.repeat_hours
    ):
        numbers = range(due, due + 1)
    else:
        return ""
    row.told_round += 1
    made = 0
    for number in numbers:
        made += raise_notice(
            db,
            tenant_id,
            LATE_SERIOUS if case.serious else LATE,
            key=f"escalation:{row.id}:{number}:{row.told_round}",
            values={
                "number": case.number,
                "late": str(int(late)),
                "held": _held(db, tenant_id, row),
                "link": NoticePage(kind=row.subject_type, record=row.subject_reference),
            },
            **_who(number, levels[number - 1], case),
        )
    row.told_level, row.told_at, row.nobody = due, now, not made
    return "told" if made else "nobody"


def _reason(exc: Exception) -> str:
    """What may be listed: the kind of fault, and a refusal's own words. A
    database fault's text can carry values, so only its kind is kept."""
    said = f": {exc}" if isinstance(exc, ValueError | DomainError) else ""
    return f"{type(exc).__name__}{said}"[:200]


def _summary(
    db: Session,
    tenant_id: UUID,
    policy: EscalationPolicy,
    older: list[EscalationInstance],
    now: datetime,
) -> int:
    """One notice, once, for the older cases of a policy that are still open and
    not taken, to who manages policies. How many it counted."""
    still: set[tuple[str, str]] = set()
    for row in older:
        try:
            with db.begin_nested():
                case = case_of(db, tenant_id, row.subject_type, row.subject_reference)
                if case is not None and case.open:
                    still.add((row.subject_type, row.subject_reference))
                row.fault = None
        except Exception as exc:  # noqa: BLE001 - one case never stops the others
            _LOG.warning("escalation %s was not read: %s", row.id, type(exc).__name__)
            row.fault = _reason(exc)
    if not still:
        return 0
    managers = [person.id for person in holders(db, tenant_id, MANAGE_RIGHT)]
    if raise_notice(
        db,
        tenant_id,
        OLDER,
        key=f"older:{policy.id}:{policy.on_since.isoformat()}",
        values={"count": str(len(still)), "policy": policy.name},
        audiences={"person": managers},
    ):
        policy.summary_at = now
    return len(still)


def tell(db: Session, *, tenant_id: UUID, now: datetime) -> dict[str, int]:
    counts = {"told": 0, "nobody": 0, "failed": 0, "older": 0}
    hours = _Hours(db, tenant_id)
    open_ones = db.execute(
        select(EscalationInstance, EscalationPolicyVersion, EscalationPolicy)
        .join(
            EscalationPolicyVersion,
            EscalationPolicyVersion.id == EscalationInstance.policy_version_id,
        )
        .join(EscalationPolicy, EscalationPolicy.id == EscalationInstance.policy_id)
        .where(
            EscalationInstance.tenant_id == tenant_id,
            EscalationInstance.status.in_(LIVE_STATUSES),
            EscalationPolicy.active.is_(True),
        )
        .order_by(EscalationInstance.raised_at, EscalationInstance.id)
        .with_for_update(of=EscalationInstance, skip_locked=True)
    ).all()
    older: dict[UUID, tuple[EscalationPolicy, list[EscalationInstance]]] = {}
    for row, version, policy in open_ones:
        if policy.on_since is None:
            # on before anything told: counting starts now
            policy.on_since = now
        if _aware(row.raised_at) < _aware(policy.on_since):
            if row.status == EscalationStatus.OPEN and policy.summary_at is None:
                older.setdefault(policy.id, (policy, []))[1].append(row)
            continue
        try:
            with db.begin_nested():
                said = _one(db, tenant_id, row, version, hours, now)
                row.fault = None
        except Exception as exc:  # noqa: BLE001 - one case never stops the others
            _LOG.warning("escalation %s was not told: %s", row.id, type(exc).__name__)
            row.fault = _reason(exc)
            said = "failed"
        if said:
            counts[said] += 1
    for policy, held in older.values():
        try:
            with db.begin_nested():
                counts["older"] += _summary(db, tenant_id, policy, held, now)
        except Exception as exc:  # noqa: BLE001 - nor does one policy's summary
            _LOG.warning("summary of %s failed: %s", policy.id, type(exc).__name__)
            for row in held:
                row.fault = _reason(exc)
    db.flush()
    return counts


def tell_escalations(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        counts = tell(db, tenant_id=tenant_id, now=datetime.now(UTC))
    return JobOutcome(
        detail=", ".join(f"{name} {count}" for name, count in counts.items()),
        counters=counts,
    )


__all__ = [
    "LATE",
    "OLDER",
    "OLDER_TEXTS",
    "TEXTS",
    "levels_of",
    "tell",
    "tell_escalations",
]
