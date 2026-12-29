"""Response-time promises, and the four things they are deliberately not.

A response obligation is one promise about time on one subject: answer within
N seconds, resolve within M. The clock that measures it is the only thing this
module owns.

It is NOT the consequence. `dotmac-operational-escalations` decides whether a
breach should escalate, under which policy version, to what level and who
answered — for tickets, outages and inboxes alike. A breach here is an
append-only OBSERVATION with no status, and the commands RETURN the escalation
requests a product forwards.

It is NOT a scheduler. `dotmac-durable-timers` owns scheduling; this module
exposes a bounded, indexed sweep the assembly drives, and never rescans.

It is NOT delivery. Messaging and Integrator own transport and its outcomes.

It is NOT the subject. `subject_reference` is opaque — a ticket, a conversation,
a work order. The module never reads what the promise is about, which is what
lets four domains share one clock.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID


class ResponseObligationError(Exception):
    """Base refusal."""


class Conflict(ResponseObligationError):
    """The policy, target or clock state is inadmissible."""


class ObligationKind(enum.StrEnum):
    """The four promises a support desk actually makes.

    They are separate clocks, not one "SLA", because they start and stop at
    different moments and a desk can hit one while missing another. Collapsing
    them is how "we answered in 3 minutes" and "they waited 4 hours in the
    queue" end up as the same number.
    """

    FIRST_RESPONSE = "FIRST_RESPONSE"
    NEXT_RESPONSE = "NEXT_RESPONSE"
    QUEUE_WAIT = "QUEUE_WAIT"
    RESOLUTION = "RESOLUTION"


class ClockStatus(enum.StrEnum):
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    MET = "MET"
    BREACHED = "BREACHED"
    CANCELLED = "CANCELLED"
    # Measured, with no target to meet or miss: only the running time is kept.
    ENDED = "ENDED"


LIVE_STATUSES = (ClockStatus.RUNNING, ClockStatus.PAUSED)
FINAL_STATUSES = (
    ClockStatus.MET,
    ClockStatus.BREACHED,
    ClockStatus.ENDED,
    ClockStatus.CANCELLED,
)

# The steps a policy's `match_order` may name, in the order a default policy
# tries them. `typed` is the due time a person typed (it is not a target row);
# the others are `match_kind` values of a target row.
MATCH_STEPS = ("typed", "subcategory", "category", "team", "priority", "default")
DEFAULT_MATCH_ORDER = MATCH_STEPS
TARGET_MATCH_KINDS = MATCH_STEPS[1:]

DUE_SOURCES = ("target", "typed", "changed", "imported")


class ObservationKind(enum.StrEnum):
    """A threshold the clock crossed. Both are facts, neither is a decision."""

    WARNING = "WARNING"
    BREACH = "BREACH"


@dataclass(frozen=True, slots=True)
class RegisterPolicy:
    """A named promise set for one subject type.

    `subject_type` is an open product-declared string, not an enum: the source
    already carried ticket, work_order, project and project_task, and a shared
    owner that enumerates its consumers' subjects has to be edited every time a
    new one adopts it.
    """

    code: str
    name: str
    subject_type: str


@dataclass(frozen=True, slots=True)
class Subject:
    """What a clock measures: an open type and the owner's own reference.

    Two subjects with the same reference and different types are different
    subjects (a ticket and a task may share a number).
    """

    subject_type: str
    subject_reference: str


@dataclass(frozen=True, slots=True)
class CategorySelection:
    """One value chosen in one category list (one level or two).

    The list code and the codes are the owner's data; the module only compares
    them, after the same trimming and lower-casing on both sides.
    """

    list_code: str
    category_code: str
    subcategory_code: str | None = None


@dataclass(frozen=True, slots=True)
class ClockFacts:
    """What the owner knows about the subject, for choosing a target.

    `due_at` is a due time a person typed. It is a fact for the match, not a
    target: see `StartClock` and the policy's `match_order`.
    """

    priority: str | None = None
    team: str | None = None
    categories: tuple[CategorySelection, ...] = ()
    due_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SavePolicy:
    """Create (no `expected_version`) or change (with it) a policy, by code.

    The defaults are the module's; an application loads its own values as data.
    """

    code: str
    name: str
    subject_type: str
    active: bool = True
    match_order: tuple[str, ...] = DEFAULT_MATCH_ORDER
    warning_seconds: int | None = None
    measure_without_target: bool = False
    retarget_on_change: bool = False
    first_response_enabled: bool = False
    typed_due_past_counts: bool = False


@dataclass(frozen=True, slots=True)
class SetTarget:
    """One promise: this kind of response, for this match, within this long.

    `match_kind` is one of `subcategory`, `category`, `team`, `priority`,
    `default`. `subcategory` and `category` need `list_code` and `match_ref`
    (the code in that list); `team` and `priority` need `match_ref`;
    `default` takes neither. `no_target=True` (with no seconds) stops the
    search at this step and means "no promise".

    The older shape still works: with `match_kind` left empty a `priority`
    means a `priority` row and no priority means the `default` row, so a
    desk can state "4 hours, except urgent which is 30 minutes" in two rows.

    `warning_seconds` is measured back from the due instant, not forward from
    the start: a warning is "you have this long left".

    Setting an existing match again retires the old row and adds a new one;
    clocks that already run keep what they were promised.
    """

    policy_id: UUID
    kind: ObligationKind
    target_seconds: int | None = None
    priority: str | None = None
    warning_seconds: int | None = None
    match_kind: str | None = None
    list_code: str | None = None
    match_ref: str | None = None
    no_target: bool = False


@dataclass(frozen=True, slots=True)
class StartClock:
    """Begin measuring one promise against one subject.

    `dedup_key` makes starting idempotent. A conversation that arrives twice
    through a retried webhook must not acquire two first-response clocks, since
    the second would be measured from the wrong instant and breach later.
    """

    policy_code: str
    subject_reference: str
    kind: ObligationKind
    started_at: datetime
    dedup_key: str
    priority: str | None = None
    facts: ClockFacts = field(default_factory=ClockFacts)
    # A due time a person typed. It wins in round 1 and, in a later round,
    # counts only while it is still ahead of the round's start.
    due_at: datetime | None = None


class PauseReason(enum.StrEnum):
    """Why a clock stopped counting. Recorded, never inferred.

    `OUTSIDE_BUSINESS_HOURS` is how a calendar reaches this module: the product
    pauses at close and resumes at open. Deliberately no calendar engine lives
    here — see the README. A pause with no recorded reason cannot answer "why
    was this clock stopped for fourteen hours", which is the first question
    asked about every disputed breach.
    """

    WAITING_ON_CUSTOMER = "WAITING_ON_CUSTOMER"
    WAITING_ON_THIRD_PARTY = "WAITING_ON_THIRD_PARTY"
    OUTSIDE_BUSINESS_HOURS = "OUTSIDE_BUSINESS_HOURS"
    SUSPENDED_BY_OPERATOR = "SUSPENDED_BY_OPERATOR"


@dataclass(frozen=True, slots=True)
class PauseClock:
    clock_id: UUID
    reason: PauseReason
    paused_at: datetime
    actor_reference: str | None = None
    note: str | None = None


@dataclass(frozen=True, slots=True)
class ResumeClock:
    clock_id: UUID
    resumed_at: datetime
    actor_reference: str | None = None


@dataclass(frozen=True, slots=True)
class CompleteClock:
    """The promise was kept — or missed, if this lands after `due_at`.

    Completion does not erase a breach. A clock completed late is `BREACHED`
    with a completion time, because "we answered, eventually" and "we answered
    in time" are different facts and only one of them is the promise.
    """

    clock_id: UUID
    completed_at: datetime
    actor_reference: str | None = None


@dataclass(frozen=True, slots=True)
class CancelClock:
    """The promise stopped applying — the subject was merged, withdrawn, or
    resolved by something other than a response. Not a breach, not a success."""

    clock_id: UUID
    cancelled_at: datetime
    reason: str
    actor_reference: str | None = None


@dataclass(frozen=True, slots=True)
class EscalationRequested:
    """What a product forwards to `dotmac-operational-escalations`.

    Returned, never delivered: modules never import each other. The `dedup_key`
    is derived from the observation, so a re-run of the sweep asks for the same
    escalation rather than a second one.
    """

    observation_id: UUID
    clock_id: UUID
    subject_type: str
    subject_reference: str
    kind: ObligationKind
    observation: ObservationKind
    severity: str
    dedup_key: str
    due_at: datetime
    observed_at: datetime
    round: int = 1
    due_revision: int = 0


@dataclass(frozen=True, slots=True)
class DueRun:
    """What one bounded run recorded, and when to look next."""

    warned: tuple[UUID, ...]
    late: tuple[UUID, ...]
    escalation_requests: tuple[EscalationRequested, ...]
    next_check_at: datetime | None
    failed: tuple[UUID, ...] = ()


@dataclass(frozen=True, slots=True)
class ClockView:
    """A clock as the module answers for it: plain values, no session.

    `late` is a fact about a live (or finished) clock, not a state:
    `breached_at` is set once the due time passed without a finish.
    `escalations` holds only the requests the command that returned this
    view created (an empty tuple otherwise).
    """

    id: UUID
    policy_id: UUID
    subject_type: str
    subject_reference: str
    kind: ObligationKind
    round: int
    status: ClockStatus
    priority: str | None
    target_id: UUID | None
    target_seconds: int | None
    warning_seconds: int | None
    due_source: str | None
    started_at: datetime
    due_at: datetime | None
    warn_at: datetime | None
    due_revision: int
    paused_at: datetime | None
    total_paused_seconds: int
    settled_at: datetime | None
    settlement_reason: str | None
    breached_at: datetime | None
    next_check_at: datetime | None
    escalations: tuple[EscalationRequested, ...] = ()
    team_ref: str | None = None
    category_ref: str | None = None
    facts_kept_at: datetime | None = None

    @property
    def late(self) -> bool:
        return self.breached_at is not None

    @property
    def live(self) -> bool:
        return self.status in LIVE_STATUSES

    @property
    def subject(self) -> Subject:
        return Subject(self.subject_type, self.subject_reference)


@dataclass(frozen=True, slots=True)
class ImportedPause:
    reason: str
    paused_at: datetime
    resumed_at: datetime | None = None
    actor_reference: str | None = None
    note: str | None = None
    resumed_by_settlement: bool = False


@dataclass(frozen=True, slots=True)
class ImportedObservation:
    kind: ObservationKind
    due_at: datetime
    observed_at: datetime
    due_revision: int = 0


@dataclass(frozen=True, slots=True)
class ImportClock:
    """A clock from another system, with its own id, dates, waits and
    observations, written as given. Repeating it returns the same id."""

    id: UUID
    policy_code: str
    subject_reference: str
    kind: ObligationKind
    status: ClockStatus
    started_at: datetime
    round: int = 1
    due_at: datetime | None = None
    warn_at: datetime | None = None
    priority: str | None = None
    due_source: str | None = None
    target_seconds: int | None = None
    warning_seconds: int | None = None
    due_revision: int = 0
    settled_at: datetime | None = None
    settlement_reason: str | None = None
    breached_at: datetime | None = None
    team_ref: str | None = None
    category_ref: str | None = None
    #: When the facts (team, category, priority) were kept. Left empty, a clock
    #: that brings a team or category is marked with its settled_at (else its
    #: started_at); one that brings none stays unmarked, as an old row.
    facts_kept_at: datetime | None = None
    pauses: tuple[ImportedPause, ...] = ()
    observations: tuple[ImportedObservation, ...] = ()


@dataclass(frozen=True, slots=True)
class Page:
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True, slots=True)
class LateFilter:
    """Clocks that are late. By default only the ones still open."""

    subject_type: str | None = None
    kind: ObligationKind | None = None
    policy_id: UUID | None = None
    priority: str | None = None
    late_since: datetime | None = None
    late_before: datetime | None = None
    include_finished: bool = False


@dataclass(frozen=True, slots=True)
class LatePage:
    items: tuple[ClockView, ...]
    total: int


@dataclass(frozen=True, slots=True)
class Period:
    """Clocks that settled in [start, end)."""

    start: datetime
    end: datetime
    subject_type: str | None = None
    kind: ObligationKind | None = None


RESULT_GROUPS = ("kind", "subject_type", "priority", "policy", "team", "category")


@dataclass(frozen=True, slots=True)
class PolicyRef:
    """What another module needs to know of a stored policy."""

    policy_id: UUID
    retarget_on_change: bool
    #: An inactive policy takes no new clock and holds no due date.
    active: bool


@dataclass(frozen=True, slots=True)
class ResultRow:
    group: str | None
    met: int
    breached: int
    ended: int
    cancelled: int
    #: For results grouped by team, category or priority: whether the clocks of
    #: this row had their facts kept (False: old rows, where a report falls back
    #: to the ticket). None for other groupings.
    facts_kept: bool | None = None

    @property
    def total(self) -> int:
        return self.met + self.breached + self.ended + self.cancelled


def stop_code(status: str, reason: str | None = None) -> str:
    """`status` or `status:reason`. The longer code is looked up first, so a
    status can stop the clock while one reason under it does not."""
    status = " ".join(str(status).strip().lower().split())
    if not status:
        raise ValueError("a stop code needs a status")
    if reason is None or not str(reason).strip():
        return status
    return f"{status}:{' '.join(str(reason).strip().lower().split())}"


__all__ = [
    "CancelClock",
    "CategorySelection",
    "ClockFacts",
    "ClockStatus",
    "ClockView",
    "CompleteClock",
    "Conflict",
    "DEFAULT_MATCH_ORDER",
    "DUE_SOURCES",
    "DueRun",
    "EscalationRequested",
    "FINAL_STATUSES",
    "PolicyRef",
    "ImportClock",
    "ImportedObservation",
    "ImportedPause",
    "LIVE_STATUSES",
    "LateFilter",
    "LatePage",
    "MATCH_STEPS",
    "ObligationKind",
    "ObservationKind",
    "Page",
    "PauseClock",
    "PauseReason",
    "Period",
    "RESULT_GROUPS",
    "RegisterPolicy",
    "ResponseObligationError",
    "ResultRow",
    "ResumeClock",
    "SavePolicy",
    "SetTarget",
    "StartClock",
    "Subject",
    "TARGET_MATCH_KINDS",
    "stop_code",
]
