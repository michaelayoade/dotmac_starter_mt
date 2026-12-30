"""Telling people of an alarm: once when it opens and once when it is over.
While nobody takes it, the escalation levels tell, as for any other case.

A rule tells nobody until it is switched on. An alarm that hangs under another
tells nobody; one is told only after a wait, so the device above it has had
its turn to be read. Who: the rule's role and group, and whoever the notice's
own rule names. A named role nobody holds, and a trouble with no role set, go
to the super administrators. Quiet hours are the notice's: the serious notice has
its own.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    Contribution,
    ContributionError,
    Partner,
    active_contributions,
)
from dotmac_kernel.jobs import JobOutcome, JobSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.modules import ModuleManifest, ModulePlane
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_operational_escalations import (
    Case,
    EscalationEvent,
    EscalationStatus,
    SettleEscalation,
    Subject,
    acknowledge_escalation,
    install_cases,
    open_for,
    raise_for_event,
    raised_by_events,
    resolve_escalation,
)
from dotmac_operational_escalations.ports import EscalationPortsNotInstalled
from dotmac_template_studio import NOTICE_POINT, NoticeType, raise_notice
from dotmac_template_studio.notice_service import role_choices
from dotmac_template_studio.notices import group_choices
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_network_observability import settings
from dotmac_network_observability.behind import PATHS, hang
from dotmac_network_observability.contracts import AlertState
from dotmac_network_observability.definitions import TELLING
from dotmac_network_observability.models import AlarmRule, Alert
from dotmac_network_observability.troubles import quiet, reached, watch

SUBJECT: Final = "alert"
TRIGGER: Final = "unanswered"
_ACTOR: Final = "network_observability"


def _ended(db: Session, tenant_id: UUID, key: str) -> str | None:
    alert = db.get(Alert, UUID(key.split(":")[1]))
    if alert is None or alert.tenant_id != tenant_id:
        return "gone"
    if alert.state != AlertState.OPEN.value:
        return "over"
    return "hangs under another" if alert.under_id else None


def _notice(code: str, label: str, **more: Any) -> NoticeType:
    return NoticeType(
        code=code,
        label=label,
        variables=("device", "alarm", "severity"),
        sample={"device": "router-1", "alarm": "Not answering", "severity": "major"},
        **more,
    )


ALARM: Final = _notice(
    "network_observability.alarm", "Network alarm", still_valid=_ended
)
SERIOUS: Final = _notice(
    "network_observability.alarm_serious", "Serious network alarm", still_valid=_ended
)

OVER: Final = _notice("network_observability.alarm_over", "Network alarm over")
NOTICES: Final = (ALARM, SERIOUS, OVER)
TEXTS: Final = (
    MessageText(ALARM.code, "{severity} alarm: {device}", "{device}: {alarm}."),
    MessageText(SERIOUS.code, "Serious alarm: {device}", "{device}: {alarm}."),
    MessageText(OVER.code, "Alarm over: {device}", "{device}: {alarm} is over."),
)


def _setting(db: Session, tenant_id: UUID, spec: Any) -> Any:
    return resolve_value(db, settings.DOMAIN, spec.key, tenant_id=tenant_id)


def _named(rule_ref: str) -> str:
    return "Network trouble" if rule_ref.startswith("troubles:") else rule_ref


def _send(
    db: Session,
    tenant_id: UUID,
    alert: Alert,
    rule: AlarmRule | None,
    notice: NoticeType,
    key: str,
    roles: set[str],
) -> None:
    groups = []
    if rule is not None:
        if rule.told_role:
            roles = roles | {rule.told_role}
        if rule.told_group:
            kind, _, record = rule.told_group.partition(":")
            groups.append((kind, UUID(record)))
    if not groups and (roles or alert.rule_ref.startswith("troubles:")):
        roles = reached(db, tenant_id, roles)
    raise_notice(
        db,
        tenant_id,
        notice,
        key=key,
        values={
            "device": alert.subject_ref,
            "alarm": rule.name if rule else _named(alert.rule_ref),
            "severity": alert.severity,
        },
        roles=sorted(roles),
        groups=groups,
    )


def _serious(db: Session, tenant_id: UUID, alert: Alert) -> NoticeType:
    words = str(_setting(db, tenant_id, settings.SERIOUS))
    serious = {word.strip().lower() for word in words.split(",")}
    return SERIOUS if alert.severity.lower() in serious else ALARM


def _live(db: Session, tenant_id: UUID, alert: Alert) -> tuple[Any, ...]:
    subject = Subject(SUBJECT, str(alert.id))
    found = open_for(db, scope=TenantScope(tenant_id), subjects=[subject])
    return found.get(subject, ())


def _open(db: Session, tenant_id: UUID, *where: Any) -> list[Alert]:
    return list(
        db.scalars(
            select(Alert)
            .where(Alert.tenant_id == tenant_id, *where)
            .order_by(Alert.opened_at, Alert.id)
        )
    )


def _case(db: Session, tenant_id: UUID, reference: str) -> Case | None:
    """The device is what the case is called; the rule's role and group are
    its team."""
    alert = db.get(Alert, UUID(reference))
    if alert is None or alert.tenant_id != tenant_id:
        return None
    rule = None
    if alert.rule_ref.startswith("rule:"):
        rule = db.get(AlarmRule, UUID(alert.rule_ref.removeprefix("rule:")))
    role = (
        str(_setting(db, tenant_id, settings.TROUBLES_ROLE) or "").strip()
        if alert.rule_ref.startswith("troubles:")
        else (rule.told_role if rule else None)
    )
    groups, leaders = [], []
    if rule is not None and rule.told_group:
        kind, _, record = rule.told_group.partition(":")
        groups.append((kind, UUID(record)))
        if kind.startswith("workforce."):
            leaders.append(("workforce.team_lead", UUID(record)))
    team_roles = {role} if role else set()
    if not groups and (role or alert.rule_ref.startswith("troubles:")):
        team_roles = reached(db, tenant_id, team_roles)
    return Case(
        number=alert.subject_ref,
        open=alert.state == AlertState.OPEN.value and alert.under_id is None,
        team=tuple(groups),
        team_roles=tuple(sorted(team_roles)),
        leaders=tuple(leaders),
        serious=_serious(db, tenant_id, alert) is SERIOUS,
    )


# somebody working an alarm stops the whole telling, unless the policy says not
install_cases(SUBJECT, _case, later_after_taken=False, office_hours=False)
raised_by_events(SUBJECT, TRIGGER)


def tell(db: Session, *, tenant_id: UUID, now: datetime) -> dict[str, int]:
    counts = {"told": 0, "over": 0}
    scope = TenantScope(tenant_id)
    rules = {
        f"rule:{rule.id}": rule
        for rule in db.scalars(
            select(AlarmRule).where(AlarmRule.tenant_id == tenant_id)
        )
    }
    troubles = str(_setting(db, tenant_id, settings.TROUBLES_ROLE) or "").strip()
    wait = timedelta(seconds=int(_setting(db, tenant_id, settings.TELL_AFTER)))
    standing = (Alert.state == AlertState.OPEN.value, Alert.under_id.is_(None))
    listed_only = quiet(db, tenant_id)
    for alert in _open(
        db, tenant_id, *standing, Alert.told_at.is_(None), Alert.opened_at <= now - wait
    ):
        rule = rules.get(alert.rule_ref)
        # a trouble has no rule of its own: one setting says who hears of it
        reported = alert.rule_ref.startswith("troubles:")
        if alert.rule_ref in listed_only:
            continue  # told once its source says it may be
        if not (reported or (rule is not None and rule.tell)):
            continue
        _send(
            db,
            tenant_id,
            alert,
            rule,
            _serious(db, tenant_id, alert),
            f"alarm:{alert.id}",
            {troubles} if reported and troubles else set(),
        )
        alert.told_at = now
        counts["told"] += 1
        try:
            with conflict_savepoint(db):
                raise_for_event(
                    db,
                    scope=scope,
                    event=EscalationEvent(
                        subject_type=SUBJECT,
                        subject_reference=str(alert.id),
                        trigger=TRIGGER,
                        event_key=f"alarm:{alert.id}",
                        at=now,
                        severity=alert.severity,
                    ),
                )
        except EscalationPortsNotInstalled:
            pass
    for alert in _open(
        db,
        tenant_id,
        Alert.state != AlertState.OPEN.value,
        Alert.told_at.is_not(None),
        Alert.over_told_at.is_(None),
    ):
        _send(
            db,
            tenant_id,
            alert,
            rules.get(alert.rule_ref),
            OVER,
            f"alarm:{alert.id}:over",
            {troubles}
            if troubles and alert.rule_ref.startswith("troubles:")
            else set(),
        )
        try:
            for view in _live(db, tenant_id, alert):
                with conflict_savepoint(db):
                    resolve_escalation(
                        db,
                        scope=scope,
                        command=SettleEscalation(view.id, _ACTOR, "over", now),
                    )
        except EscalationPortsNotInstalled:
            pass
        alert.over_told_at = now
        counts["over"] += 1
    db.flush()
    return counts


def take(
    db: Session, *, tenant_id: UUID, alert: Alert, actor: UUID, now: datetime
) -> None:
    """Somebody has it: no further level is told."""
    alert.taken_by, alert.taken_at = actor, now
    try:
        for view in _live(db, tenant_id, alert):
            if view.status is EscalationStatus.OPEN:
                with conflict_savepoint(db):
                    acknowledge_escalation(
                        db,
                        scope=TenantScope(tenant_id),
                        command=SettleEscalation(view.id, str(actor), at=now),
                    )
    except EscalationPortsNotInstalled:
        pass
    db.flush()


def tell_alarms(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    try:
        paths = [entry.target for entry in active_contributions(PATHS)]
    except ContributionError:
        paths = []
    now = datetime.now(UTC)
    with sessions.transaction() as db:
        watch(db, tenant_id, now)
        if paths:  # an alarm closed by a person may free those under it
            hang(db, tenant_id=tenant_id, paths=paths[0])
        counts = tell(db, tenant_id=tenant_id, now=now)
    return JobOutcome(
        detail=", ".join(f"{name} {count}" for name, count in counts.items()),
        counters=counts,
    )


#: The link: it is composed where all three modules are.
LINK = "network_observability_telling"


class _Telling:
    def roles(self, db: Session, tenant_id: UUID) -> list[str]:
        return list(role_choices(db, tenant_id))

    def groups(self, db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
        return group_choices(db, tenant_id)

    def take(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        alert: Alert,
        actor: UUID,
        now: datetime,
    ) -> None:
        take(db, tenant_id=tenant_id, alert=alert, actor=actor, now=now)


module = ModuleManifest(
    code=LINK,
    version="0.1.0a1",
    core=False,
    joins=("network_observability", "template_studio", "operational_escalations"),
    job_package="dotmac_network_observability",
    effects=("none",),
    contributions=(
        *(Contribution(NOTICE_POINT, notice) for notice in NOTICES),
        *(Contribution(MESSAGE_TEXTS_POINT, text) for text in TEXTS),
        Contribution(TELLING, Partner(LINK, _Telling())),
    ),
    jobs=(
        JobSpec(
            code="tell_alarms",
            handler="dotmac_network_observability.telling:tell_alarms",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=60,
            hard_limit_seconds=300,
            description="Tell of new, untaken and ended alarms.",
        ),
    ),
)

__all__ = ["ALARM", "NOTICES", "OVER", "SERIOUS", "take", "tell", "tell_alarms"]
