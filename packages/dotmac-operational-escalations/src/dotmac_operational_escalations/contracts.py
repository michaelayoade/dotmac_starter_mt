"""Operational escalation commands, vocabularies and outcomes."""

from __future__ import annotations

import enum
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID


class EscalationError(Exception):
    """Base refusal."""


class Conflict(EscalationError):
    """The policy, version or instance state is inadmissible."""


class EscalationStatus(enum.StrEnum):
    OPEN = "OPEN"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    RESOLVED = "RESOLVED"
    CANCELLED = "CANCELLED"


class PolicyVersionState(enum.StrEnum):
    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    RETIRED = "RETIRED"


@dataclass(frozen=True, slots=True)
class RegisterPolicy:
    code: str
    name: str
    subject_type: str
    trigger: str


LIVE_STATUSES = (EscalationStatus.OPEN, EscalationStatus.ACKNOWLEDGED)

# What an owner or watcher is: a part (a structural word) and a pointer. The
# kind and the reference are the application's own vocabulary and ids; the
# module stores no person, address or account of its own. Only the role of the
# one main owner is structural.
PART_OWNER = "owner"
PART_WATCHER = "watcher"
PARTS = (PART_OWNER, PART_WATCHER)
MAIN_OWNER_ROLE = "main"

# Why `raise_for_event` raised nothing for one policy. Answers, not failures.
SKIP_NO_ACTIVE_VERSION = "no_active_version"
SKIP_BELOW_SEVERITY = "below_severity"
SKIP_BELOW_AFFECTED = "below_affected"
SKIP_NOT_FLAGGED = "not_flagged"
SKIP_COOLDOWN = "cooldown"
SKIP_ALREADY_OPEN = "already_open"
SKIP_SEVERITY_UNKNOWN = "severity_unknown"
SKIP_SEVERITY_TOO_LONG = "severity_too_long"
SKIP_NO_SEVERITY_ORDER = "no_severity_order"
SKIP_REASONS = (
    SKIP_NO_ACTIVE_VERSION,
    SKIP_BELOW_SEVERITY,
    SKIP_SEVERITY_UNKNOWN,
    SKIP_SEVERITY_TOO_LONG,
    SKIP_NO_SEVERITY_ORDER,
    SKIP_BELOW_AFFECTED,
    SKIP_NOT_FLAGGED,
    SKIP_COOLDOWN,
    SKIP_ALREADY_OPEN,
)


@dataclass(frozen=True, slots=True)
class Subject:
    subject_type: str
    subject_reference: str


@dataclass(frozen=True, slots=True)
class ChannelRule:
    """Who is asked on one channel. `who` and `roles` are the app's words
    (for example owners, watchers, a watcher role); the module only stores and
    returns them. It does not send anything."""

    channel: str
    who: tuple[str, ...] = ()
    roles: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SavePolicy:
    """Create (no `expected_version`) or change (with it) a policy by code.
    `subject_type` empty means any subject, and an empty trigger means any
    trigger. The trigger keeps the app's own case. Once a version exists the subject type and trigger are fixed."""

    code: str
    name: str
    subject_type: str | None
    trigger: str | None  # no default: "every trigger" (None) must be said on purpose


@dataclass(frozen=True, slots=True)
class Level:
    """Who is told once a case is this many working hours late. With nobody
    chosen, level 1 is who has it (else their team) and level 2 the team's
    leader; a further level must choose."""

    after_hours: int
    roles: tuple[str, ...] = ()
    people: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DraftPolicyVersion:
    """The tunables of one immutable escalation level.

    `channels` names the delivery channels an escalation ASKS for. This module
    performs no delivery and stores no delivery outcome — Messaging/Integrator
    owns that, and Durable Timers owns the scheduling the intervals imply.
    """

    policy_id: UUID
    level: int
    channels: tuple[str, ...]
    minimum_severity: str | None = None
    unowned_after_seconds: int | None = None
    unresolved_after_seconds: int | None = None
    cooldown_seconds: int = 0
    minimum_affected: int | None = None
    flagged_only: bool = False
    channel_rules: tuple[ChannelRule, ...] = ()
    levels: tuple[Level, ...] = ()
    repeat_hours: int = 24
    #: Whether later levels are told after somebody has the case; None: as its
    #: kind of case starts.
    after_taken: bool | None = None
    #: Which hours count: "always" or "working"; None: as its kind of case starts.
    clock: str | None = None


@dataclass(frozen=True, slots=True)
class RaiseEscalation:
    policy_id: UUID
    subject_reference: str
    dedup_key: str
    severity: str | None = None
    raised_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SettleEscalation:
    escalation_id: UUID
    actor_reference: str
    reason: str | None = None
    at: datetime | None = None


@dataclass(frozen=True, slots=True)
class EscalationEvent:
    """Something happened to a subject that a policy may want to escalate.

    `event_key` makes the event idempotent. `context` holds ids and codes only
    (flat, short values); the module refuses anything else, so a message body
    or an address cannot be stored here by accident.
    """

    subject_type: str
    subject_reference: str
    trigger: str
    event_key: str
    at: datetime
    severity: str | None = None
    affected: int | None = None
    flagged: bool = False
    context: Mapping[str, str | int | bool | None] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Skipped:
    """`escalation_id` is the live escalation that is why nothing new was raised
    (reason `already_open`); empty for every other reason."""

    policy_id: UUID
    reason: str
    escalation_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class SeverityWord:
    """One severity word and its rank. Words may share a rank (`minor` and `low`);
    a higher rank is more severe."""

    word: str
    rank: int


# Today's words, as STARTING DATA an application loads with `set_severities`
# (the module itself holds no order). `normal` is left out on purpose: today's
# code does not know it, and a policy would alert on every normal ticket. The
# wiring translates what the clock module sends into these words.
STARTING_SEVERITIES = (
    SeverityWord("info", 0),
    SeverityWord("low", 1),
    SeverityWord("minor", 1),
    SeverityWord("warning", 2),
    SeverityWord("medium", 2),
    SeverityWord("moderate", 2),
    SeverityWord("high", 3),
    SeverityWord("major", 3),
    SeverityWord("critical", 4),
)


@dataclass(frozen=True, slots=True)
class RaiseOutcome:
    """`raised` are the escalations this event created or already had;
    `skipped` says, per policy, why nothing was raised. A skip is never an
    error: the caller's save goes on."""

    raised: tuple[UUID, ...]
    skipped: tuple[Skipped, ...]


@dataclass(frozen=True, slots=True)
class SetOwner:
    """Make this the subject's main owner (replacing the last one). With no
    target the subject becomes unowned."""

    subject_type: str
    subject_reference: str
    target_kind: str | None
    target_ref: str | None
    at: datetime


@dataclass(frozen=True, slots=True)
class AddWatcher:
    subject_type: str
    subject_reference: str
    target_kind: str
    target_ref: str
    at: datetime
    role: str = "watcher"


@dataclass(frozen=True, slots=True)
class RemoveWatcher:
    subject_type: str
    subject_reference: str
    target_kind: str
    target_ref: str
    at: datetime


@dataclass(frozen=True, slots=True)
class LinkRoom:
    subject_type: str
    subject_reference: str
    provider: str
    room_ref: str
    at: datetime
    label: str | None = None


@dataclass(frozen=True, slots=True)
class UnlinkRoom:
    subject_type: str
    subject_reference: str
    provider: str
    room_ref: str
    at: datetime


@dataclass(frozen=True, slots=True)
class PolicyView:
    """A policy with the terms of its active version. `active` is the policy's own
    switch (a switched-off policy raises nothing)."""

    id: UUID
    code: str
    name: str
    subject_type: str | None
    trigger: str | None
    version_id: UUID
    version: int
    level: int
    channels: tuple[str, ...]
    channel_rules: tuple[ChannelRule, ...]
    minimum_severity: str | None
    minimum_affected: int | None
    flagged_only: bool
    unowned_after_seconds: int | None
    unresolved_after_seconds: int | None
    cooldown_seconds: int
    active: bool = True


@dataclass(frozen=True, slots=True)
class EscalationView:
    id: UUID
    policy_id: UUID | None
    policy_version_id: UUID
    subject_type: str
    subject_reference: str
    trigger: str
    level: int
    severity: str | None
    status: EscalationStatus
    raised_at: datetime
    acknowledged_at: datetime | None
    acknowledged_by_reference: str | None
    settled_at: datetime | None
    settlement_reason: str | None
    affected: int | None
    flagged: bool
    send_after: datetime | None
    context: Mapping[str, str | int | bool | None]
    channels: tuple[str, ...]
    channel_rules: tuple[ChannelRule, ...]


@dataclass(frozen=True, slots=True)
class ParticipantView:
    id: UUID
    subject_type: str
    subject_reference: str
    part: str
    role: str
    target_kind: str
    target_ref: str
    active: bool
    added_at: datetime
    left_at: datetime | None


@dataclass(frozen=True, slots=True)
class RoomView:
    id: UUID
    subject_type: str
    subject_reference: str
    provider: str
    room_ref: str
    label: str | None
    active: bool


@dataclass(frozen=True, slots=True)
class ImportPolicy:
    """A policy and its versions from another system, with its own ids."""

    id: UUID
    code: str
    name: str
    subject_type: str | None
    trigger: str | None
    versions: tuple[ImportVersion, ...] = ()
    # What Sub's policy row carries that this module does not apply. Anything
    # but empty is refused on import and listed for staff, never dropped.
    scope_type: str | None = None
    scope_id: str | None = None
    active: bool = True


@dataclass(frozen=True, slots=True)
class ImportVersion:
    id: UUID
    version: int
    level: int
    channels: tuple[str, ...]
    state: PolicyVersionState
    minimum_severity: str | None = None
    minimum_affected: int | None = None
    flagged_only: bool = False
    unowned_after_seconds: int | None = None
    unresolved_after_seconds: int | None = None
    cooldown_seconds: int = 0
    channel_rules: tuple[ChannelRule, ...] = ()
    activated_at: datetime | None = None
    retired_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ImportInstance:
    id: UUID
    policy_version_id: UUID
    subject_type: str
    subject_reference: str
    trigger: str
    level: int
    dedup_key: str
    status: EscalationStatus
    raised_at: datetime
    policy_id: UUID | None = None
    severity: str | None = None
    affected: int | None = None
    flagged: bool = False
    send_after: datetime | None = None
    context: Mapping[str, str | int | bool | None] = field(default_factory=dict)
    acknowledged_at: datetime | None = None
    acknowledged_by_reference: str | None = None
    settled_at: datetime | None = None
    settlement_reason: str | None = None


@dataclass(frozen=True, slots=True)
class ImportParticipant:
    id: UUID
    subject_type: str
    subject_reference: str
    part: str
    role: str
    target_kind: str
    target_ref: str
    added_at: datetime
    active: bool = True
    left_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ImportRoom:
    id: UUID
    subject_type: str
    subject_reference: str
    provider: str
    room_ref: str
    label: str | None = None
    active: bool = True


__all__ = [
    "LIVE_STATUSES",
    "MAIN_OWNER_ROLE",
    "PARTS",
    "PART_OWNER",
    "PART_WATCHER",
    "SKIP_ALREADY_OPEN",
    "SKIP_BELOW_AFFECTED",
    "SKIP_BELOW_SEVERITY",
    "SKIP_COOLDOWN",
    "SKIP_NOT_FLAGGED",
    "SKIP_NO_ACTIVE_VERSION",
    "SKIP_REASONS",
    "SKIP_SEVERITY_UNKNOWN",
    "SKIP_NO_SEVERITY_ORDER",
    "SKIP_SEVERITY_TOO_LONG",
    "STARTING_SEVERITIES",
    "SeverityWord",
    "AddWatcher",
    "ChannelRule",
    "EscalationEvent",
    "EscalationView",
    "ImportInstance",
    "ImportParticipant",
    "ImportPolicy",
    "ImportRoom",
    "ImportVersion",
    "LinkRoom",
    "ParticipantView",
    "PolicyView",
    "RaiseOutcome",
    "RemoveWatcher",
    "RoomView",
    "SavePolicy",
    "SetOwner",
    "Skipped",
    "Subject",
    "UnlinkRoom",
    "Conflict",
    "DraftPolicyVersion",
    "EscalationError",
    "EscalationStatus",
    "PolicyVersionState",
    "RaiseEscalation",
    "RegisterPolicy",
    "SettleEscalation",
]
