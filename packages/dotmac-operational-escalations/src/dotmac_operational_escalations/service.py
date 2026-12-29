"""Escalation policy versions and instances.

Ported from `dotmac_sub`'s `app/models/operational_escalation.py`. Two source
behaviours are deliberately NOT ported:

* **Deliveries.** Sub keeps `operational_escalation_deliveries` beside the
  policy, which makes the escalation owner also the delivery owner. Messaging
  and Integrator own transport; this module records only that an escalation was
  raised, acknowledged, resolved or cancelled.
* **A mutable policy row.** Editing Sub's policy rewrites the terms every
  already-open escalation was raised under. Here terms are immutable per
  version and an instance binds the exact version.

Cooldown is enforced as a REFUSAL to raise, not as a suppressed delivery, since
suppression is a transport decision and "should this escalation exist" is ours.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import and_, or_, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_operational_escalations.contracts import (
    LIVE_STATUSES,
    MAIN_OWNER_ROLE,
    PART_OWNER,
    PART_WATCHER,
    PARTS,
    SKIP_ALREADY_OPEN,
    SKIP_BELOW_AFFECTED,
    SKIP_BELOW_SEVERITY,
    SKIP_COOLDOWN,
    SKIP_NO_ACTIVE_VERSION,
    SKIP_NO_SEVERITY_ORDER,
    SKIP_NOT_FLAGGED,
    SKIP_SEVERITY_TOO_LONG,
    SKIP_SEVERITY_UNKNOWN,
    AddWatcher,
    ChannelRule,
    Conflict,
    DraftPolicyVersion,
    EscalationEvent,
    EscalationStatus,
    EscalationView,
    ImportInstance,
    ImportParticipant,
    ImportPolicy,
    ImportRoom,
    LinkRoom,
    ParticipantView,
    PolicyVersionState,
    PolicyView,
    RaiseEscalation,
    RaiseOutcome,
    RegisterPolicy,
    RemoveWatcher,
    RoomView,
    SavePolicy,
    SetOwner,
    SettleEscalation,
    SeverityWord,
    Skipped,
    Subject,
    UnlinkRoom,
)
from dotmac_operational_escalations.models import (
    EscalationInstance,
    EscalationParticipant,
    EscalationPolicy,
    EscalationPolicyVersion,
    EscalationRoom,
    EscalationSeverity,
)
from dotmac_operational_escalations.ports import (
    ACKNOWLEDGED_EVENT,
    CANCELLED_EVENT,
    RAISED_EVENT,
    RESOLVED_EVENT,
    EscalationNotice,
    escalation_ports,
)

_LIVE = frozenset(LIVE_STATUSES)


MAX_SEVERITY = 40  # the width of the severity column


#: Named where switching a policy off cancels its cases.
_SWITCH = "operational_escalations"


def _tenant(scope: TenantScope) -> UUID:
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-operational-escalations requires TenantScope")
    return scope.tenant_id


def _required(value: str, field: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError(f"{field} must not be empty")
    return value


def _policy(db: Session, tenant_id: UUID, policy_id: UUID) -> EscalationPolicy:
    row = db.scalar(
        select(EscalationPolicy).where(
            EscalationPolicy.tenant_id == tenant_id, EscalationPolicy.id == policy_id
        )
    )
    if row is None:
        raise Conflict("escalation policy was not found in the tenant")
    return row


def register_policy(
    db: Session, *, scope: TenantScope, command: RegisterPolicy
) -> EscalationPolicy:
    tenant_id = _tenant(scope)
    code = _required(command.code, "code").upper()
    existing = db.scalar(
        select(EscalationPolicy).where(
            EscalationPolicy.tenant_id == tenant_id, EscalationPolicy.code == code
        )
    )
    if existing is not None:
        raise Conflict("escalation policy code is already registered in the tenant")
    row = EscalationPolicy(
        tenant_id=tenant_id,
        code=code,
        name=_required(command.name, "name"),
        subject_type=_required(command.subject_type, "subject type").upper(),
        trigger=_required(command.trigger, "trigger").upper(),
    )
    db.add(row)
    db.flush()
    return row


def draft_policy_version(
    db: Session, *, scope: TenantScope, command: DraftPolicyVersion
) -> EscalationPolicyVersion:
    tenant_id = _tenant(scope)
    policy = _policy(db, tenant_id, command.policy_id)
    if command.level < 1:
        raise Conflict("escalation level starts at 1")
    if command.cooldown_seconds < 0:
        raise Conflict("cooldown must not be negative")
    if not command.channels:
        raise Conflict("a policy version must request at least one channel")
    if command.minimum_affected is not None and command.minimum_affected < 0:
        raise Conflict("a minimum affected count must not be negative")
    if command.repeat_hours < 1:
        raise Conflict("a repeat is at least one working hour")
    before = -1
    for number, level in enumerate(command.levels, 1):
        if level.after_hours <= before:
            raise Conflict("each level comes later than the one before")
        if number > 2 and not (level.roles or level.people):
            raise Conflict("a further level names who is told")
        before = level.after_hours
    minimum = _known_severity(db, tenant_id, command.minimum_severity)
    highest = db.scalar(
        select(EscalationPolicyVersion.version)
        .where(
            EscalationPolicyVersion.tenant_id == tenant_id,
            EscalationPolicyVersion.policy_id == policy.id,
        )
        .order_by(EscalationPolicyVersion.version.desc())
        .limit(1)
    )
    row = EscalationPolicyVersion(
        tenant_id=tenant_id,
        policy_id=policy.id,
        version=(highest or 0) + 1,
        level=command.level,
        channels=[
            _required(channel, "channel").upper() for channel in command.channels
        ],
        minimum_severity=minimum,
        unowned_after_seconds=command.unowned_after_seconds,
        unresolved_after_seconds=command.unresolved_after_seconds,
        cooldown_seconds=command.cooldown_seconds,
        minimum_affected=command.minimum_affected,
        flagged_only=command.flagged_only,
        channel_rules=_rules_to_json(
            command.channel_rules,
            [_required(channel, "channel").upper() for channel in command.channels],
        ),
        state=PolicyVersionState.DRAFT,
        levels=[
            {
                "after_hours": level.after_hours,
                "roles": list(level.roles),
                "people": list(level.people),
            }
            for level in command.levels
        ],
        repeat_hours=command.repeat_hours,
        after_taken=command.after_taken,
        clock=command.clock,
    )
    db.add(row)
    db.flush()
    return row


def activate_policy_version(
    db: Session, *, scope: TenantScope, version_id: UUID, at: datetime | None = None
) -> EscalationPolicyVersion:
    """Make one version current; retire whichever version it replaces.

    Exactly one ACTIVE version per policy, so "which terms apply now" has a
    single answer rather than being resolved by ordering. The policy row is
    locked, the replaced version is retired and flushed first, and only then
    is the new one activated, so two activations queue instead of colliding on
    the one-active rule.
    """
    tenant_id = _tenant(scope)
    version = db.scalar(
        select(EscalationPolicyVersion).where(
            EscalationPolicyVersion.tenant_id == tenant_id,
            EscalationPolicyVersion.id == version_id,
        )
    )
    if version is None:
        raise Conflict("escalation policy version was not found in the tenant")
    db.scalar(
        select(EscalationPolicy.id)
        .where(
            EscalationPolicy.tenant_id == tenant_id,
            EscalationPolicy.id == version.policy_id,
        )
        .with_for_update()
    )
    db.refresh(version)
    if version.state is not PolicyVersionState.DRAFT:
        raise Conflict("only a draft policy version can be activated")
    moment = at or datetime.now(UTC)
    current = _active_version(db, tenant_id, version.policy_id)
    if current is not None:
        current.state = PolicyVersionState.RETIRED
        current.retired_at = moment
        db.flush()
    version.state = PolicyVersionState.ACTIVE
    version.activated_at = moment
    policy = _policy(db, tenant_id, version.policy_id)
    if policy.active and policy.on_since is None:
        policy.on_since = moment
    db.flush()
    return version


def _active_version(
    db: Session, tenant_id: UUID, policy_id: UUID
) -> EscalationPolicyVersion | None:
    return db.scalar(
        select(EscalationPolicyVersion).where(
            EscalationPolicyVersion.tenant_id == tenant_id,
            EscalationPolicyVersion.policy_id == policy_id,
            EscalationPolicyVersion.state == PolicyVersionState.ACTIVE,
        )
    )


def raise_escalation(
    db: Session, *, scope: TenantScope, command: RaiseEscalation
) -> EscalationInstance:
    """The older one-policy form. It takes the same path as `raise_for_event`
    (same limits, cooldown, one-live rule and event) but keeps its contract: a
    skip is a `Conflict`, and the answer is the escalation row."""
    tenant_id = _tenant(scope)
    policy = _policy(db, tenant_id, command.policy_id)
    if not policy.active:
        raise Conflict("the policy is switched off")
    if policy.subject_type is None or policy.trigger is None:
        raise Conflict("a policy for any subject or trigger needs raise_for_event")
    event = EscalationEvent(
        subject_type=policy.subject_type,
        subject_reference=command.subject_reference,
        trigger=policy.trigger,
        event_key=command.dedup_key,
        at=_aware(command.raised_at or datetime.now(UTC), "raised_at"),
        severity=command.severity,
    )
    outcome = _raise_under(db, scope, policy, event, _vocabulary(db, tenant_id))
    if isinstance(outcome, Skipped):
        raise Conflict(f"escalation was not raised: {outcome.reason}")
    return _instance(db, tenant_id, outcome)


def _instance(db: Session, tenant_id: UUID, escalation_id: UUID) -> EscalationInstance:
    """The escalation, locked and re-read, so two settlements queue."""
    row = db.scalar(
        select(EscalationInstance)
        .where(
            EscalationInstance.tenant_id == tenant_id,
            EscalationInstance.id == escalation_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise Conflict("escalation was not found in the tenant")
    return row


def _notice(
    db: Session, scope: TenantScope, event_type: str, row: EscalationInstance
) -> None:
    """Tell the application's bus, in the caller's save. Ids and codes only."""
    escalation_ports().events.emit(
        db,
        scope,
        EscalationNotice(
            event_type,
            {
                "escalation_id": str(row.id),
                "policy_id": None if row.policy_id is None else str(row.policy_id),
                "policy_version_id": str(row.policy_version_id),
                "subject_type": row.subject_type,
                "subject_reference": row.subject_reference,
                "trigger": row.trigger,
                "level": row.level,
                "severity": row.severity,
                "status": row.status.value,
                "dedup_key": row.dedup_key,
            },
        ),
    )


def acknowledge_escalation(
    db: Session, *, scope: TenantScope, command: SettleEscalation
) -> EscalationInstance:
    instance = _instance(db, _tenant(scope), command.escalation_id)
    if instance.status is not EscalationStatus.OPEN:
        raise Conflict("only an open escalation can be acknowledged")
    instance.status = EscalationStatus.ACKNOWLEDGED
    instance.acknowledged_at = command.at or datetime.now(UTC)
    instance.acknowledged_by_reference = _required(
        command.actor_reference, "actor reference"
    )
    db.flush()
    _notice(db, scope, ACKNOWLEDGED_EVENT, instance)
    return instance


def resolve_escalation(
    db: Session, *, scope: TenantScope, command: SettleEscalation
) -> EscalationInstance:
    instance = _instance(db, _tenant(scope), command.escalation_id)
    if instance.status not in _LIVE:
        raise Conflict("only a live escalation can be resolved")
    instance.status = EscalationStatus.RESOLVED
    instance.settled_at = command.at or datetime.now(UTC)
    instance.settlement_reason = command.reason
    db.flush()
    _notice(db, scope, RESOLVED_EVENT, instance)
    return instance


def cancel_escalation(
    db: Session, *, scope: TenantScope, command: SettleEscalation
) -> EscalationInstance:
    """Cancel an escalation that should never have been raised.

    Distinct from resolving: resolution says the underlying condition ended,
    cancellation says the escalation itself was wrong. Collapsing the two loses
    the only signal that a policy is misconfigured.
    """
    instance = _instance(db, _tenant(scope), command.escalation_id)
    if instance.status not in _LIVE:
        raise Conflict("only a live escalation can be cancelled")
    instance.status = EscalationStatus.CANCELLED
    instance.settled_at = command.at or datetime.now(UTC)
    instance.settlement_reason = _required(command.reason or "", "cancellation reason")
    db.flush()
    _notice(db, scope, CANCELLED_EVENT, instance)
    return instance


# -- Raising from events, owners, watchers, rooms, reads -----------------------


def _aware(value: datetime, field: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return value


def _instant(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


_CONTEXT_KEYS = 30
_CONTEXT_TEXT = 200


def _context(raw: Mapping[str, object] | None) -> dict[str, Any]:
    """Ids and codes only: a flat mapping of short values. Anything that could
    be a message body, a list or a nested record is refused."""
    out: dict[str, Any] = {}
    for key, value in (raw or {}).items():
        if not isinstance(key, str) or not key.strip() or len(key) > 60:
            raise Conflict("context keys are short non-empty words")
        if value is not None and not isinstance(value, bool | int | str):
            raise Conflict("context holds ids and codes only (text, number, yes/no)")
        if isinstance(value, str) and len(value) > _CONTEXT_TEXT:
            raise Conflict("context values are short ids and codes, not text")
        out[key] = value
    if len(out) > _CONTEXT_KEYS:
        raise Conflict("context holds too many keys")
    return out


def _rules_to_json(rules: Sequence[ChannelRule], channels: Sequence[str]) -> list[Any]:
    out = []
    for rule in rules:
        channel = _required(rule.channel, "channel").upper()
        if channel not in channels:
            raise Conflict("a channel rule names a channel the version does not ask for")
        out.append(
            {
                "channel": channel,
                "who": [_required(w, "who") for w in rule.who],
                "roles": [_required(r, "role") for r in rule.roles],
            }
        )
    return out


def _rules_from_json(raw: Sequence[Any] | None) -> tuple[ChannelRule, ...]:
    return tuple(
        ChannelRule(
            channel=str(item["channel"]),
            who=tuple(item.get("who", ())),
            roles=tuple(item.get("roles", ())),
        )
        for item in (raw or ())
    )


def _version_view_parts(version: EscalationPolicyVersion) -> tuple[Any, Any]:
    return (
        tuple(str(c) for c in version.channels),
        _rules_from_json(version.channel_rules),
    )


def _escalation_view(
    row: EscalationInstance, version: EscalationPolicyVersion
) -> EscalationView:
    channels, rules = _version_view_parts(version)
    return EscalationView(
        id=row.id,
        policy_id=row.policy_id,
        policy_version_id=row.policy_version_id,
        subject_type=row.subject_type,
        subject_reference=row.subject_reference,
        trigger=row.trigger,
        level=row.level,
        severity=row.severity,
        status=row.status,
        raised_at=row.raised_at,
        acknowledged_at=row.acknowledged_at,
        acknowledged_by_reference=row.acknowledged_by_reference,
        settled_at=row.settled_at,
        settlement_reason=row.settlement_reason,
        affected=row.affected,
        flagged=row.flagged,
        send_after=row.send_after,
        context=dict(row.context or {}),
        channels=channels,
        channel_rules=rules,
    )


def _views(db: Session, tenant_id: UUID, rows: Sequence[EscalationInstance]) -> tuple[EscalationView, ...]:
    ids = {row.policy_version_id for row in rows}
    versions = (
        {
            v.id: v
            for v in db.scalars(
                select(EscalationPolicyVersion).where(
                    EscalationPolicyVersion.tenant_id == tenant_id,
                    EscalationPolicyVersion.id.in_(ids),
                )
            )
        }
        if ids
        else {}
    )
    return tuple(_escalation_view(row, versions[row.policy_version_id]) for row in rows)


def _participant_view(row: EscalationParticipant) -> ParticipantView:
    return ParticipantView(
        id=row.id,
        subject_type=row.subject_type,
        subject_reference=row.subject_reference,
        part=row.part,
        role=row.role,
        target_kind=row.target_kind,
        target_ref=row.target_ref,
        active=row.active,
        added_at=row.added_at,
        left_at=row.left_at,
    )


def _room_view(row: EscalationRoom) -> RoomView:
    return RoomView(
        id=row.id,
        subject_type=row.subject_type,
        subject_reference=row.subject_reference,
        provider=row.provider,
        room_ref=row.room_ref,
        label=row.label,
        active=row.active,
    )


def save_policy(
    db: Session,
    *,
    scope: TenantScope,
    command: SavePolicy,
    expected_version: int | None,
) -> UUID:
    """Create (no `expected_version`) or change (with it) a policy by code.

    The trigger keeps the app's own case; an empty subject type means any
    subject. Repeating a create with the same values returns the same id. Once
    a version exists the subject type and the trigger cannot change.
    """
    tenant_id = _tenant(scope)
    code = _required(command.code, "code")
    name = _required(command.name, "name")
    trigger = (
        _required(command.trigger, "trigger") if command.trigger is not None else None
    )
    subject_type = (
        _required(command.subject_type, "subject type")
        if command.subject_type is not None
        else None
    )
    row = db.scalar(
        select(EscalationPolicy)
        .where(EscalationPolicy.tenant_id == tenant_id, EscalationPolicy.code == code)
        .with_for_update()
    )
    if row is None:
        if expected_version is not None:
            raise Conflict("escalation policy was not found in the tenant")
        row = EscalationPolicy(
            tenant_id=tenant_id,
            code=code,
            name=name,
            subject_type=subject_type,
            trigger=trigger,
            version=1,
        )
        db.add(row)
        db.flush()
        return row.id
    unchanged = (
        row.name == name and row.subject_type == subject_type and row.trigger == trigger
    )
    if expected_version is None:
        if unchanged:
            return row.id
        raise Conflict("escalation policy already exists; give its expected version")
    if row.version != expected_version:
        raise Conflict("escalation policy changed since it was read")
    if unchanged:
        return row.id
    if (row.subject_type != subject_type or row.trigger != trigger) and db.scalar(
        select(EscalationPolicyVersion.id)
        .where(
            EscalationPolicyVersion.tenant_id == tenant_id,
            EscalationPolicyVersion.policy_id == row.id,
        )
        .limit(1)
    ):
        raise Conflict("a policy with versions cannot change its subject type or trigger")
    row.name, row.subject_type, row.trigger = name, subject_type, trigger
    row.version += 1
    db.flush()
    return row.id


def _event_key(
    policy_id: UUID,
    subject_type: str,
    subject_reference: str,
    event_key: str,
    trigger: str | None = None,
) -> str:
    """The same event key on two subjects is two events. Under a policy for any
    trigger it is also two events for two triggers."""
    extra = f":{trigger}" if trigger else ""
    key = f"event:{policy_id}:{subject_type}:{subject_reference}{extra}:{event_key}"
    if len(key) <= 200:
        return key
    digest = hashlib.sha256(
        f"{subject_type}\0{subject_reference}\0{trigger or ''}\0{event_key}".encode()
    ).hexdigest()
    return f"event:{policy_id}:{digest}"


def _word(value: str) -> str:
    return " ".join(value.strip().lower().split())


def _vocabulary(db: Session, tenant_id: UUID) -> dict[str, int]:
    return {
        row.word: row.rank
        for row in db.scalars(
            select(EscalationSeverity).where(EscalationSeverity.tenant_id == tenant_id)
        )
    }


def _known_severity(db: Session, tenant_id: UUID, word: str | None) -> str | None:
    """A minimum severity must be a word of the tenant's order, or the policy
    could never match and nobody would know."""
    if word is None:
        return None
    normal = _word(word)
    if not normal:
        raise Conflict("a minimum severity must not be empty")
    if normal not in _vocabulary(db, tenant_id):
        raise Conflict(f"minimum severity '{normal}' is not in the severity order")
    return normal


def set_severities(
    db: Session, *, scope: TenantScope, words: Sequence[SeverityWord]
) -> tuple[SeverityWord, ...]:
    """Add words to the order or change their ranks (several may share a rank).
    Words are never removed: a policy may name one. Repeating changes nothing."""
    tenant_id = _tenant(scope)
    wanted: dict[str, int] = {}
    for item in words:
        word = _word(item.word)
        if not word or len(word) > MAX_SEVERITY:
            raise Conflict("a severity word is 1 to 40 characters")
        if item.rank < 0:
            raise Conflict("a severity rank must not be negative")
        if wanted.get(word, item.rank) != item.rank:
            raise Conflict(f"severity word '{word}' is given two ranks")
        wanted[word] = item.rank
    rows = {
        row.word: row
        for row in db.scalars(
            select(EscalationSeverity)
            .where(EscalationSeverity.tenant_id == tenant_id)
            .with_for_update()
        )
    }
    for word, rank in wanted.items():
        row = rows.get(word)
        if row is None:
            db.add(EscalationSeverity(tenant_id=tenant_id, word=word, rank=rank))
        elif row.rank != rank:
            row.rank = rank
    db.flush()
    return severities(db, scope=scope)


def severities(db: Session, *, scope: TenantScope) -> tuple[SeverityWord, ...]:
    tenant_id = _tenant(scope)
    return tuple(
        SeverityWord(word, rank)
        for word, rank in sorted(
            _vocabulary(db, tenant_id).items(), key=lambda kv: (kv[1], kv[0])
        )
    )


def _severity_ok(
    minimum: str | None, actual: str | None, vocab: Mapping[str, int]
) -> bool | None:
    """True: meets the minimum. False: below it. None: cannot be compared
    (a word the order does not hold, or none given)."""
    if minimum is None:
        return True
    if actual is None:
        return None
    want, have = vocab.get(_word(minimum)), vocab.get(_word(actual))
    if want is None:
        # A minimum the order does not hold (only an imported policy can have
        # one): as today, any event that carries a severity passes.
        return True
    if have is None:
        return None
    return have >= want


def deactivate_policy(db: Session, *, scope: TenantScope, policy_id: UUID) -> None:
    """Switch a policy off: it raises nothing more and its open cases stop.
    Versions and the history stay. Repeating is fine."""
    tenant_id = _tenant(scope)
    row = _policy(db, tenant_id, policy_id)
    if row.active:
        row.active = False
        row.on_since = row.summary_at = None
        db.flush()
    live = db.scalars(
        select(EscalationInstance.id).where(
            EscalationInstance.tenant_id == tenant_id,
            EscalationInstance.policy_id == policy_id,
            EscalationInstance.status.in_(LIVE_STATUSES),
        )
    ).all()
    for escalation in live:
        cancel_escalation(
            db,
            scope=scope,
            command=SettleEscalation(escalation, _SWITCH, "policy switched off"),
        )


def reactivate_policy(db: Session, *, scope: TenantScope, policy_id: UUID) -> None:
    tenant_id = _tenant(scope)
    row = _policy(db, tenant_id, policy_id)
    if not row.active:
        row.active = True
        row.on_since = datetime.now(UTC)
        db.flush()


def _raise_under(
    db: Session,
    scope: TenantScope,
    policy: EscalationPolicy,
    event: EscalationEvent,
    vocab: Mapping[str, int],
) -> UUID | Skipped:
    """One policy, one event: the id of the escalation (new, or the one this
    very event made before), or why there is none."""
    tenant_id = scope.tenant_id
    subject_type = _required(event.subject_type, "subject type")
    subject_reference = _required(event.subject_reference, "subject reference")
    at = _aware(event.at, "at")
    version = _active_version(db, tenant_id, policy.id)
    if version is None:
        return Skipped(policy.id, SKIP_NO_ACTIVE_VERSION)
    event_trigger = _required(event.trigger, "trigger")
    dedup_key = _event_key(
        policy.id,
        subject_type,
        subject_reference,
        _required(event.event_key, "event key"),
        event_trigger if policy.trigger is None else None,
    )
    replay = db.scalar(
        select(EscalationInstance.id).where(
            EscalationInstance.tenant_id == tenant_id,
            EscalationInstance.dedup_key == dedup_key,
        )
    )
    if replay is not None:
        return replay
    if version.minimum_severity is not None and not vocab:
        # No severity words are loaded: a minimum cannot be judged, and it must
        # not turn into "send to everyone".
        return Skipped(policy.id, SKIP_NO_SEVERITY_ORDER)
    if event.severity is not None and len(event.severity) > MAX_SEVERITY:
        return Skipped(policy.id, SKIP_SEVERITY_TOO_LONG)
    verdict = _severity_ok(version.minimum_severity, event.severity, vocab)
    if verdict is None:
        return Skipped(policy.id, SKIP_SEVERITY_UNKNOWN)
    if verdict is False:
        return Skipped(policy.id, SKIP_BELOW_SEVERITY)
    if version.minimum_affected is not None and (
        event.affected is None or event.affected < version.minimum_affected
    ):
        return Skipped(policy.id, SKIP_BELOW_AFFECTED)
    if version.flagged_only and not event.flagged:
        return Skipped(policy.id, SKIP_NOT_FLAGGED)
    same = (
        EscalationInstance.tenant_id == tenant_id,
        EscalationInstance.policy_id == policy.id,
        EscalationInstance.subject_type == subject_type,
        EscalationInstance.subject_reference == subject_reference,
        EscalationInstance.trigger == event_trigger,
    )
    live = db.scalar(
        select(EscalationInstance.id)
        .where(*same, EscalationInstance.status.in_(LIVE_STATUSES))
        .limit(1)
    )
    if live is not None:
        return Skipped(policy.id, SKIP_ALREADY_OPEN, live)
    if version.cooldown_seconds and db.scalar(
        select(EscalationInstance.id)
        .where(
            *same,
            EscalationInstance.raised_at
            >= at - timedelta(seconds=version.cooldown_seconds),
        )
        .limit(1)
    ):
        return Skipped(policy.id, SKIP_COOLDOWN)
    row = EscalationInstance(
        tenant_id=tenant_id,
        policy_id=policy.id,
        policy_version_id=version.id,
        subject_type=subject_type,
        subject_reference=subject_reference,
        trigger=event_trigger,
        level=version.level,
        severity=event.severity,
        dedup_key=dedup_key,
        status=EscalationStatus.OPEN,
        raised_at=at,
        affected=event.affected,
        flagged=bool(event.flagged),
        # With no delay, sending is due when the event happened.
        send_after=at + timedelta(seconds=version.unresolved_after_seconds or 0),
        context=_context(event.context),
    )
    try:
        with conflict_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError:
        winner = db.scalar(
            select(EscalationInstance).where(
                EscalationInstance.tenant_id == tenant_id,
                EscalationInstance.dedup_key == dedup_key,
            )
        )
        if winner is not None:
            return winner.id
        live = db.scalar(
            select(EscalationInstance.id)
            .where(*same, EscalationInstance.status.in_(LIVE_STATUSES))
            .limit(1)
        )
        return Skipped(policy.id, SKIP_ALREADY_OPEN, live)
    _notice(db, scope, RAISED_EVENT, row)
    return row.id


def raise_for_event(
    db: Session, *, scope: TenantScope, event: EscalationEvent
) -> RaiseOutcome:
    """Raise an escalation under every active policy that matches the event.

    A policy that does not raise is reported in `skipped` with a reason (no
    active version, below the severity or affected count, a severity that
    cannot be compared, not flagged, already open, inside its cooldown);
    nothing here raises an error for a skip, so a second event inside a
    cooldown never breaks the caller's save. Repeating an event (same
    `event_key` on the same subject) returns what it raised. The severity order
    is the tenant's stored one (`set_severities`).
    """
    tenant_id = _tenant(scope)
    subject_type = _required(event.subject_type, "subject type")
    trigger = _required(event.trigger, "trigger")
    _context(event.context)
    _aware(event.at, "at")
    found = db.scalars(
        select(EscalationPolicy)
        .where(
            EscalationPolicy.tenant_id == tenant_id,
            EscalationPolicy.active.is_(True),
            or_(EscalationPolicy.trigger.is_(None), EscalationPolicy.trigger == trigger),
            or_(
                EscalationPolicy.subject_type.is_(None),
                EscalationPolicy.subject_type == subject_type,
            ),
        )
        .order_by(EscalationPolicy.code)
    ).all()
    vocab = _vocabulary(db, tenant_id)
    raised: list[UUID] = []
    skipped: list[Skipped] = []
    for policy in found:
        outcome = _raise_under(db, scope, policy, event, vocab)
        if isinstance(outcome, Skipped):
            skipped.append(outcome)
        else:
            raised.append(outcome)
    return RaiseOutcome(raised=tuple(raised), skipped=tuple(skipped))


def cancel_for_subject(
    db: Session,
    *,
    scope: TenantScope,
    subject_type: str,
    subject_reference: str,
    at: datetime,
    reason: str,
    trigger: str | None = None,
) -> int:
    """Cancel the live escalations of one subject (it was finished, merged or
    removed), or only those of one trigger. One somebody has taken ends too, and
    keeps who had it and since when: left live it would stop every later warning
    of the same thing. Returns how many; none is not an error."""
    tenant_id = _tenant(scope)
    moment = _aware(at, "at")
    why = _required(reason, "cancellation reason")
    rows = db.scalars(
        select(EscalationInstance)
        .where(
            EscalationInstance.tenant_id == tenant_id,
            EscalationInstance.subject_type == _required(subject_type, "subject type"),
            EscalationInstance.subject_reference
            == _required(subject_reference, "subject reference"),
            EscalationInstance.status.in_(LIVE_STATUSES),
            *([EscalationInstance.trigger == trigger] if trigger else []),
        )
        .order_by(EscalationInstance.raised_at, EscalationInstance.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    for row in rows:
        row.status = EscalationStatus.CANCELLED
        row.settled_at = moment
        row.settlement_reason = why
    db.flush()
    for row in rows:
        _notice(db, scope, CANCELLED_EVENT, row)
    return len(rows)


def _live_participant(
    db: Session, tenant_id: UUID, conditions: Sequence[Any]
) -> EscalationParticipant | None:
    return db.scalar(
        select(EscalationParticipant)
        .where(
            EscalationParticipant.tenant_id == tenant_id,
            EscalationParticipant.active.is_(True),
            *conditions,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _leave(db: Session, row: EscalationParticipant, at: datetime) -> None:
    """A participant leaves at `at`, or at the time they joined if `at` is
    earlier (two writers a moment apart must not break each other's save)."""
    row.active = False
    row.left_at = max(_instant(at), _instant(row.added_at))
    db.flush()


def set_owner(
    db: Session, *, scope: TenantScope, command: SetOwner
) -> ParticipantView | None:
    """Make the target the subject's main owner, replacing the last one. With
    no target the subject is left unowned. Repeating changes nothing. Two
    writers at once never break each other: the later answer stands."""
    tenant_id = _tenant(scope)
    subject_type = _required(command.subject_type, "subject type")
    reference = _required(command.subject_reference, "subject reference")
    at = _aware(command.at, "at")
    where = (
        EscalationParticipant.subject_type == subject_type,
        EscalationParticipant.subject_reference == reference,
        EscalationParticipant.part == PART_OWNER,
        EscalationParticipant.role == MAIN_OWNER_ROLE,
    )
    if command.target_kind is None or command.target_ref is None:
        if command.target_kind is not None or command.target_ref is not None:
            raise Conflict("an owner needs a kind and a reference, or neither")
        current = _live_participant(db, tenant_id, where)
        if current is not None:
            _leave(db, current, at)
        return None
    kind = _required(command.target_kind, "target kind")
    ref = _required(command.target_ref, "target reference")
    for _attempt in range(2):
        current = _live_participant(db, tenant_id, where)
        if current is not None:
            if current.target_kind == kind and current.target_ref == ref:
                return _participant_view(current)
            _leave(db, current, at)
        row = EscalationParticipant(
            tenant_id=tenant_id,
            subject_type=subject_type,
            subject_reference=reference,
            part=PART_OWNER,
            role=MAIN_OWNER_ROLE,
            target_kind=kind,
            target_ref=ref,
            active=True,
            added_at=at,
        )
        try:
            with conflict_savepoint(db):
                db.add(row)
                db.flush()
        except IntegrityError:
            continue
        return _participant_view(row)
    winner = _live_participant(db, tenant_id, where)
    return None if winner is None else _participant_view(winner)


def add_watcher(
    db: Session, *, scope: TenantScope, command: AddWatcher
) -> ParticipantView:
    tenant_id = _tenant(scope)
    subject_type = _required(command.subject_type, "subject type")
    reference = _required(command.subject_reference, "subject reference")
    kind = _required(command.target_kind, "target kind")
    ref = _required(command.target_ref, "target reference")
    role = _required(command.role, "role")
    at = _aware(command.at, "at")
    where = (
        EscalationParticipant.subject_type == subject_type,
        EscalationParticipant.subject_reference == reference,
        EscalationParticipant.part == PART_WATCHER,
        EscalationParticipant.target_kind == kind,
        EscalationParticipant.target_ref == ref,
    )
    existing = _live_participant(db, tenant_id, where)
    if existing is not None:
        if existing.role != role:
            existing.role = role
            db.flush()
        return _participant_view(existing)
    row = EscalationParticipant(
        tenant_id=tenant_id,
        subject_type=subject_type,
        subject_reference=reference,
        part=PART_WATCHER,
        role=role,
        target_kind=kind,
        target_ref=ref,
        active=True,
        added_at=at,
    )
    try:
        with conflict_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError:
        winner = _live_participant(db, tenant_id, where)
        if winner is None:
            raise Conflict("watcher could not be added") from None
        return _participant_view(winner)
    return _participant_view(row)


def remove_watcher(
    db: Session, *, scope: TenantScope, command: RemoveWatcher
) -> ParticipantView | None:
    tenant_id = _tenant(scope)
    at = _aware(command.at, "at")
    row = _live_participant(
        db,
        tenant_id,
        (
            EscalationParticipant.subject_type
            == _required(command.subject_type, "subject type"),
            EscalationParticipant.subject_reference
            == _required(command.subject_reference, "subject reference"),
            EscalationParticipant.part == PART_WATCHER,
            EscalationParticipant.target_kind
            == _required(command.target_kind, "target kind"),
            EscalationParticipant.target_ref
            == _required(command.target_ref, "target reference"),
        ),
    )
    if row is None:
        return None
    _leave(db, row, at)
    return _participant_view(row)


def _live_room(db: Session, tenant_id: UUID, command: LinkRoom | UnlinkRoom) -> EscalationRoom | None:
    return db.scalar(
        select(EscalationRoom)
        .where(
            EscalationRoom.tenant_id == tenant_id,
            EscalationRoom.subject_type == _required(command.subject_type, "subject type"),
            EscalationRoom.subject_reference
            == _required(command.subject_reference, "subject reference"),
            EscalationRoom.provider == _required(command.provider, "provider"),
            EscalationRoom.room_ref == _required(command.room_ref, "room reference"),
            EscalationRoom.active.is_(True),
        )
        .with_for_update()
    )


def link_room(db: Session, *, scope: TenantScope, command: LinkRoom) -> RoomView:
    tenant_id = _tenant(scope)
    _aware(command.at, "at")
    existing = _live_room(db, tenant_id, command)
    if existing is not None:
        return _room_view(existing)
    row = EscalationRoom(
        tenant_id=tenant_id,
        subject_type=command.subject_type.strip(),
        subject_reference=command.subject_reference.strip(),
        provider=command.provider.strip(),
        room_ref=command.room_ref.strip(),
        label=command.label,
        active=True,
    )
    try:
        with conflict_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError:
        winner = _live_room(db, tenant_id, command)
        if winner is None:
            raise Conflict("room could not be linked") from None
        return _room_view(winner)
    return _room_view(row)


def unlink_room(
    db: Session, *, scope: TenantScope, command: UnlinkRoom
) -> RoomView | None:
    tenant_id = _tenant(scope)
    _aware(command.at, "at")
    row = _live_room(db, tenant_id, command)
    if row is None:
        return None
    row.active = False
    db.flush()
    return _room_view(row)


# -- import: another system's rows, written as given ---------------------------


def _fit(value: str | None, field: str, limit: int, what: str) -> str:
    """A text that must fit its column, or a refusal that names it."""
    if value is None or not value.strip():
        raise Conflict(f"{what}: {field} is empty")
    text = value.strip()
    if len(text) > limit:
        raise Conflict(f"{what}: {field} is longer than {limit} characters")
    return text


def import_policy_notes(
    db: Session, *, scope: TenantScope, command: ImportPolicy
) -> tuple[UUID, ...]:
    """The versions of an imported policy whose minimum severity is not in the
    tenant's order. They are imported as they are (nothing lost: an event with
    a severity passes, as today) and listed here for staff. Ids only."""
    vocab = _vocabulary(db, _tenant(scope))
    return tuple(
        item.id
        for item in command.versions
        if item.minimum_severity is not None and _word(item.minimum_severity) not in vocab
    )


def import_policy(db: Session, *, scope: TenantScope, command: ImportPolicy) -> UUID:
    tenant_id = _tenant(scope)
    what = f"policy {command.id}"
    if command.scope_type or command.scope_id:
        raise Conflict(f"{what}: it is limited to a scope this module does not apply")
    trigger = (command.trigger or "").strip() or None
    if not _vocabulary(db, tenant_id) and any(
        item.minimum_severity is not None for item in command.versions
    ):
        raise Conflict(f"{what}: it has a minimum severity but no severity words are loaded")
    for item in command.versions:
        if item.minimum_severity is not None and len(_word(item.minimum_severity)) > MAX_SEVERITY:
            raise Conflict(f"{what}: a minimum severity is longer than {MAX_SEVERITY} characters")
    existing = db.scalar(
        select(EscalationPolicy).where(
            EscalationPolicy.tenant_id == tenant_id, EscalationPolicy.id == command.id
        )
    )
    if existing is not None:
        if existing.code != command.code.strip():
            raise Conflict("policy id was reused for another policy")
        return existing.id
    try:
        with conflict_savepoint(db):
            db.add(
                EscalationPolicy(
                    id=command.id,
                    tenant_id=tenant_id,
                    code=_required(command.code, "code"),
                    name=_required(command.name, "name"),
                    subject_type=command.subject_type,
                    trigger=trigger,
                    version=1,
                    active=command.active,
                )
            )
            db.flush()
            for item in command.versions:
                channels = [_required(c, "channel").upper() for c in item.channels]
                db.add(
                    EscalationPolicyVersion(
                        id=item.id,
                        tenant_id=tenant_id,
                        policy_id=command.id,
                        version=item.version,
                        level=item.level,
                        channels=channels,
                        minimum_severity=(
                            None
                            if item.minimum_severity is None
                            else _word(item.minimum_severity)
                        ),
                        minimum_affected=item.minimum_affected,
                        flagged_only=item.flagged_only,
                        unowned_after_seconds=item.unowned_after_seconds,
                        unresolved_after_seconds=item.unresolved_after_seconds,
                        cooldown_seconds=item.cooldown_seconds,
                        channel_rules=_rules_to_json(item.channel_rules, channels),
                        state=item.state,
                        activated_at=item.activated_at,
                        retired_at=item.retired_at,
                    )
                )
            db.flush()
    except IntegrityError as exc:
        raise Conflict("the imported policy conflicts with one already held") from exc
    return command.id


def import_instance(
    db: Session, *, scope: TenantScope, command: ImportInstance
) -> UUID:
    tenant_id = _tenant(scope)
    existing = db.scalar(
        select(EscalationInstance).where(
            EscalationInstance.tenant_id == tenant_id,
            EscalationInstance.id == command.id,
        )
    )
    if existing is not None:
        if existing.dedup_key != command.dedup_key:
            raise Conflict("escalation id was reused for another escalation")
        return existing.id
    version = db.scalar(
        select(EscalationPolicyVersion).where(
            EscalationPolicyVersion.tenant_id == tenant_id,
            EscalationPolicyVersion.id == command.policy_version_id,
        )
    )
    if version is None:
        raise Conflict("escalation policy version was not found in the tenant")
    if command.policy_id is not None and command.policy_id != version.policy_id:
        raise Conflict("the policy is not the one the version belongs to")
    live = command.status in LIVE_STATUSES
    if live == (command.settled_at is not None):
        raise Conflict("a live escalation has no settlement and a settled one has")
    try:
        with conflict_savepoint(db):
            db.add(
                EscalationInstance(
                    id=command.id,
                    tenant_id=tenant_id,
                    policy_id=version.policy_id,
                    policy_version_id=version.id,
                    subject_type=_fit(command.subject_type, "subject type", 80, f"escalation {command.id}"),
                    subject_reference=_fit(
                        command.subject_reference, "subject reference", 160, f"escalation {command.id}"
                    ),
                    trigger=_fit(command.trigger, "trigger", 120, f"escalation {command.id}"),
                    level=command.level,
                    severity=command.severity,
                    dedup_key=_required(command.dedup_key, "dedup key"),
                    status=command.status,
                    raised_at=command.raised_at,
                    affected=command.affected,
                    flagged=command.flagged,
                    send_after=command.send_after,
                    context=_context(command.context),
                    acknowledged_at=command.acknowledged_at,
                    acknowledged_by_reference=command.acknowledged_by_reference,
                    settled_at=command.settled_at,
                    settlement_reason=command.settlement_reason,
                )
            )
            db.flush()
    except IntegrityError as exc:
        raise Conflict("the imported escalation conflicts with one already held") from exc
    return command.id


def import_participant(
    db: Session, *, scope: TenantScope, command: ImportParticipant
) -> UUID:
    """An owner or watcher row from another system. An owner's old role
    `primary` is the main owner here. Texts that do not fit are refused by name.
    A watcher that is no longer active may have no date it left."""
    tenant_id = _tenant(scope)
    if db.scalar(
        select(EscalationParticipant.id).where(
            EscalationParticipant.tenant_id == tenant_id,
            EscalationParticipant.id == command.id,
        )
    ):
        return command.id
    what = f"participant {command.id}"
    if command.part not in PARTS:
        raise Conflict(f"{what}: a participant is an owner or a watcher")
    role = _fit(command.role, "role", 40, what)
    if command.part == PART_OWNER and role == "primary":
        role = MAIN_OWNER_ROLE
    fields = {
        "subject_type": _fit(command.subject_type, "subject type", 80, what),
        "subject_reference": _fit(command.subject_reference, "subject reference", 160, what),
        "target_kind": _fit(command.target_kind, "target kind", 20, what),
        "target_ref": _fit(command.target_ref, "target reference", 180, what),
    }
    try:
        with conflict_savepoint(db):
            db.add(
                EscalationParticipant(
                    id=command.id,
                    tenant_id=tenant_id,
                    part=command.part,
                    role=role,
                    active=command.active,
                    added_at=command.added_at,
                    left_at=None if command.active else command.left_at,
                    **fields,
                )
            )
            db.flush()
    except IntegrityError as exc:
        raise Conflict(f"{what}: it conflicts with one already held") from exc
    return command.id


def import_room(db: Session, *, scope: TenantScope, command: ImportRoom) -> UUID:
    tenant_id = _tenant(scope)
    if db.scalar(
        select(EscalationRoom.id).where(
            EscalationRoom.tenant_id == tenant_id, EscalationRoom.id == command.id
        )
    ):
        return command.id
    try:
        with conflict_savepoint(db):
            db.add(
                EscalationRoom(
                    id=command.id,
                    tenant_id=tenant_id,
                    subject_type=_fit(command.subject_type, "subject type", 80, f"room {command.id}"),
                    subject_reference=_fit(
                        command.subject_reference, "subject reference", 160, f"room {command.id}"
                    ),
                    provider=_fit(command.provider, "provider", 40, f"room {command.id}"),
                    room_ref=_fit(command.room_ref, "room reference", 180, f"room {command.id}"),
                    label=(
                        None
                        if command.label is None
                        else _fit(command.label, "label", 160, f"room {command.id}")
                    ),
                    active=command.active,
                )
            )
            db.flush()
    except IntegrityError as exc:
        raise Conflict("the imported room conflicts with one already held") from exc
    return command.id


# -- reads ---------------------------------------------------------------------


def open_for(
    db: Session, *, scope: TenantScope, subjects: Sequence[Subject]
) -> dict[Subject, tuple[EscalationView, ...]]:
    """Live escalations for many subjects in one query (oldest first)."""
    tenant_id = _tenant(scope)
    wanted = {Subject(s.subject_type.strip(), s.subject_reference.strip()) for s in subjects}
    if not wanted:
        return {}
    rows = db.scalars(
        select(EscalationInstance)
        .where(
            EscalationInstance.tenant_id == tenant_id,
            EscalationInstance.status.in_(LIVE_STATUSES),
            or_(
                *[
                    and_(
                        EscalationInstance.subject_type == s.subject_type,
                        EscalationInstance.subject_reference == s.subject_reference,
                    )
                    for s in wanted
                ]
            ),
        )
        .order_by(EscalationInstance.raised_at, EscalationInstance.id)
    ).all()
    out: dict[Subject, list[EscalationView]] = {}
    for view in _views(db, tenant_id, rows):
        out.setdefault(Subject(view.subject_type, view.subject_reference), []).append(view)
    return {key: tuple(value) for key, value in out.items()}


def history_for(
    db: Session, *, scope: TenantScope, subject: Subject
) -> tuple[EscalationView, ...]:
    """Every escalation of a subject, live or settled, oldest first."""
    tenant_id = _tenant(scope)
    rows = db.scalars(
        select(EscalationInstance)
        .where(
            EscalationInstance.tenant_id == tenant_id,
            EscalationInstance.subject_type == subject.subject_type,
            EscalationInstance.subject_reference == subject.subject_reference,
        )
        .order_by(EscalationInstance.raised_at, EscalationInstance.id)
    ).all()
    return _views(db, tenant_id, rows)


def participants_for(
    db: Session, *, scope: TenantScope, subject: Subject, active_only: bool = True
) -> tuple[ParticipantView, ...]:
    tenant_id = _tenant(scope)
    query = select(EscalationParticipant).where(
        EscalationParticipant.tenant_id == tenant_id,
        EscalationParticipant.subject_type == subject.subject_type,
        EscalationParticipant.subject_reference == subject.subject_reference,
    )
    if active_only:
        query = query.where(EscalationParticipant.active.is_(True))
    rows = db.scalars(
        query.order_by(
            EscalationParticipant.part,
            EscalationParticipant.added_at,
            EscalationParticipant.id,
        )
    )
    return tuple(_participant_view(r) for r in rows)


def rooms_for(
    db: Session, *, scope: TenantScope, subject: Subject, active_only: bool = True
) -> tuple[RoomView, ...]:
    tenant_id = _tenant(scope)
    query = select(EscalationRoom).where(
        EscalationRoom.tenant_id == tenant_id,
        EscalationRoom.subject_type == subject.subject_type,
        EscalationRoom.subject_reference == subject.subject_reference,
    )
    if active_only:
        query = query.where(EscalationRoom.active.is_(True))
    return tuple(
        _room_view(r)
        for r in db.scalars(query.order_by(EscalationRoom.provider, EscalationRoom.room_ref))
    )


def policies(
    db: Session,
    *,
    scope: TenantScope,
    trigger: str,
    subject_type: str | None = None,
    active: bool | None = None,
) -> tuple[PolicyView, ...]:
    """Policies with an active version for a trigger (for one subject type, or
    any when none is given), by code. `active` True or False keeps only the
    policies switched on or off; None (the default) lists both."""
    tenant_id = _tenant(scope)
    query = (
        select(EscalationPolicy, EscalationPolicyVersion)
        .join(
            EscalationPolicyVersion,
            and_(
                EscalationPolicyVersion.tenant_id == EscalationPolicy.tenant_id,
                EscalationPolicyVersion.policy_id == EscalationPolicy.id,
                EscalationPolicyVersion.state == PolicyVersionState.ACTIVE,
            ),
        )
        .where(
            EscalationPolicy.tenant_id == tenant_id,
            or_(
                EscalationPolicy.trigger.is_(None),
                EscalationPolicy.trigger == _required(trigger, "trigger"),
            ),
        )
        .order_by(EscalationPolicy.code)
    )
    if subject_type is not None:
        query = query.where(
            or_(
                EscalationPolicy.subject_type.is_(None),
                EscalationPolicy.subject_type == subject_type,
            )
        )
    if active is not None:
        query = query.where(EscalationPolicy.active.is_(active))
    out = []
    for policy, version in db.execute(query):
        channels, rules = _version_view_parts(version)
        out.append(
            PolicyView(
                id=policy.id,
                code=policy.code,
                name=policy.name,
                subject_type=policy.subject_type,
                trigger=policy.trigger,
                version_id=version.id,
                version=version.version,
                level=version.level,
                channels=channels,
                channel_rules=rules,
                minimum_severity=version.minimum_severity,
                minimum_affected=version.minimum_affected,
                flagged_only=version.flagged_only,
                unowned_after_seconds=version.unowned_after_seconds,
                unresolved_after_seconds=version.unresolved_after_seconds,
                cooldown_seconds=version.cooldown_seconds,
                active=policy.active,
            )
        )
    return tuple(out)


def due_to_send(
    db: Session,
    *,
    scope: TenantScope,
    now: datetime,
    limit: int = 100,
    after: tuple[datetime, UUID] | None = None,
) -> tuple[EscalationView, ...]:
    """OPEN escalations whose `send_after` has come, in (`send_after`, id)
    order, at most `limit`. Without a delay `send_after` is the event time. Page
    on with `after=(send_after, id)` of the last one seen. The module records no
    "sent": whoever delivers keeps the delivery record (keyed by the escalation
    id) and prevents doubles, and asks again."""
    tenant_id = _tenant(scope)
    now = _aware(now, "now")
    if limit < 1:
        raise ValueError("limit must be positive")
    conditions = [
        EscalationInstance.tenant_id == tenant_id,
        EscalationInstance.status == EscalationStatus.OPEN,
        EscalationInstance.send_after.is_not(None),
        EscalationInstance.send_after <= now,
    ]
    if after is not None:
        conditions.append(
            tuple_(EscalationInstance.send_after, EscalationInstance.id)
            > tuple_(_aware(after[0], "after"), after[1])
        )
    rows = db.scalars(
        select(EscalationInstance)
        .where(*conditions)
        .order_by(EscalationInstance.send_after, EscalationInstance.id)
        .limit(limit)
    ).all()
    return _views(db, tenant_id, rows)


draft_version = draft_policy_version
activate_version = activate_policy_version


__all__ = [
    "acknowledge_escalation",
    "activate_policy_version",
    "activate_version",
    "add_watcher",
    "cancel_escalation",
    "cancel_for_subject",
    "deactivate_policy",
    "draft_policy_version",
    "draft_version",
    "due_to_send",
    "history_for",
    "import_instance",
    "import_participant",
    "import_policy",
    "import_room",
    "link_room",
    "open_for",
    "participants_for",
    "policies",
    "raise_escalation",
    "raise_for_event",
    "reactivate_policy",
    "register_policy",
    "remove_watcher",
    "resolve_escalation",
    "rooms_for",
    "save_policy",
    "set_owner",
    "set_severities",
    "severities",
    "unlink_room",
]
