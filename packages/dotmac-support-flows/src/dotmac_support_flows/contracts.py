"""Typed contracts of the support wiring. Plain values and protocols only.

Everything a deployment may choose is data in :class:`FlowConfig`; the code
holds no list, trigger name, policy code or severity of its own. The package
owns no table: whatever must be kept (a failed part waiting for its retry) is
kept by the application through :class:`FaultPort`.

The save order is fixed and written once, here and nowhere else.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_workforce import AssignmentPorts, Fact, SubjectKind
from sqlalchemy.orm import Session

#: The order in which a save takes the rows that other saves may also want. A
#: save takes each resource at most once for the first time and never goes
#: back, so two saves cannot wait on each other in a circle:
#: the ticket row (ticketing's compare-and-set), the ticket's clocks, the
#: assignment turn (the one row many tickets share), the ticket's escalations,
#: and last the ticket's rating request. A brand-new row cannot be contended
#: for, so it is not a lock.
LOCK_ORDER: tuple[str, ...] = ("ticket", "clock", "turn", "escalation", "rating")

#: The parts of a save, in order. ``rules`` and ``clock`` fail the save; the
#: last two never lose the ticket change (see ``Fault``).
STEPS: tuple[str, ...] = ("rules", "clock", "escalation", "rating", "wake")
HARD_STEPS: frozenset[str] = frozenset({"rules", "clock"})
SOFT_STEPS: frozenset[str] = frozenset({"escalation", "rating"})

FaultKind = Literal["escalation", "rating", "notification"]
FAULT_KINDS: tuple[str, ...] = ("escalation", "rating", "notification")


class FlowError(Exception):
    """Base refusal of the wiring."""


class FlowMisconfigured(FlowError):
    """A deployment choice does not fit: a severity the clock asks for that the
    escalation order does not list, a missing port. Never hidden."""


@dataclass(frozen=True, slots=True)
class FlowConfig:
    """What a deployment chooses. Defaults are conventions, not rules; the
    application loads its own values as data (settings)."""

    #: The subject type used with every owner (clocks, escalations, ratings,
    #: assignment rules).
    subject_type: str = "ticket"
    #: Clock policy and the category list its targets are keyed by.
    clock_policy_code: str = "ticket"
    category_list_code: str = "ticket_category"
    #: Every level a place code may carry, and the ones the rules are told.
    #: Decisions keep the facts for good, so by default nothing finer than the
    #: local government area is sent: a street never reaches a stored decision.
    place_levels: tuple[str, ...] = ("country", "state", "lga", "finer")
    place_levels_kept: tuple[str, ...] = ("country", "state", "lga")
    #: Whether the first response is a promise of its own.
    first_response: bool = False
    #: Escalation triggers named by each moment.
    created_trigger: str = "ticket.created"
    status_trigger: str = "ticket.status_changed"
    at_risk_trigger: str = "ticket.at_risk"
    late_trigger: str = "ticket.late"
    #: What the clock module and a ticket's priority are called in the
    #: escalation module's severity words (which the application loads as
    #: data). Keys are compared trimmed and lower-cased. The clock asks for
    #: "NORMAL" for a warning and "HIGH" for a late one; "normal" is not an
    #: escalation word, so it is said here once.
    severity_words: Mapping[str, str] = field(
        default_factory=lambda: {
            "low": "low",
            "normal": "warning",
            "medium": "medium",
            "high": "high",
            "urgent": "critical",
        }
    )
    #: When an existing ticket's change runs the assignment rules again.
    #: ``any_update`` (the starting setting, as the helpdesk has always done):
    #: any staff update of the ticket (edit, move, assign of a person), unless it
    #: sets the team by hand; a reply or a confirmation does not. ``facts``: only
    #: a change of a fact the tenant listed in the rules' ``rerun_facts``.
    rerun_mode: str = "any_update"
    #: How long a failed soft part waits before its next try.
    retry_after_seconds: int = 300
    #: A part that fails this many times is no longer retried; it stays on the
    #: list as given up and is reported by ``run_due``.
    max_fault_attempts: int = 8
    #: A note left because the ticket was held by another save is reported by
    #: ``run_due`` (``busy_long``) once it has been held this long.
    busy_report_after_seconds: int = 3600
    #: The prefix of a rating cycle key; the key is ``prefix + round``.
    rating_cycle_prefix: str = "close:"
    #: Where the assignment rule's actor reference points.
    rule_actor_ref: str = "assignment-rules"
    #: The rule role that means "the ticket's assigned person".
    assignee_role: str = "assignee"

    def __post_init__(self) -> None:
        for name in (
            "subject_type",
            "clock_policy_code",
            "category_list_code",
            "created_trigger",
            "status_trigger",
            "at_risk_trigger",
            "late_trigger",
            "rating_cycle_prefix",
            "rule_actor_ref",
            "assignee_role",
        ):
            if not str(getattr(self, name)).strip():
                raise FlowMisconfigured(f"{name} must not be empty")
        if self.rerun_mode not in RERUN_MODES:
            raise FlowMisconfigured(f"rerun_mode must be one of {RERUN_MODES}")
        if self.retry_after_seconds < 1:
            raise FlowMisconfigured("retry_after_seconds must be positive")
        if self.max_fault_attempts < 1:
            raise FlowMisconfigured("max_fault_attempts must be positive")
        if self.busy_report_after_seconds < 1:
            raise FlowMisconfigured("busy_report_after_seconds must be positive")
        if not self.place_levels or set(self.place_levels_kept) - set(
            self.place_levels
        ):
            raise FlowMisconfigured("place_levels_kept must be among place_levels")
        keys = [_norm(k) for k in self.severity_words]
        if "" in keys or len(set(keys)) != len(keys):
            raise FlowMisconfigured("severity_words needs distinct, non-empty names")
        if any(not str(v).strip() for v in self.severity_words.values()):
            raise FlowMisconfigured("severity_words must name a word for each")

    def escalation_word(self, name: str | None) -> str | None:
        """The escalation module's word for a clock or priority word; None for
        none. A word this deployment did not translate is a misconfiguration,
        never a silent drop."""
        if name is None:
            return None
        want = _norm(name)
        for key, word in self.severity_words.items():
            if _norm(key) == want:
                return str(word).strip()
        raise FlowMisconfigured(f"no escalation word for severity {name!r}")


def _norm(name: str) -> str:
    return " ".join(str(name).strip().lower().split())


@dataclass(frozen=True, slots=True)
class TicketFacts:
    """What the wiring needs to know about a ticket after a change. Read by the
    application's port until ticketing carries it on the change itself."""

    ticket_id: UUID
    version: int
    status: str
    reason: str | None
    priority: str | None
    team_id: UUID | None
    person_id: UUID | None
    #: The category as a path of codes, nearest first (own code, then the
    #: parent's); empty when the ticket has none.
    category_path: tuple[str, ...]
    channel: str | None
    due_at: datetime | None
    #: The customer the rating asks, as the application names them.
    requester_ref: str | None
    requester_label: str | None
    #: The ticket's own count of closings, this one included (None when the
    #: application does not know yet; see ``round_of``).
    closes: int | None
    #: Roles a person set by hand and the rules must leave alone.
    chosen_by_person: frozenset[str] = frozenset()
    #: The ticket's tags, as codes.
    tags: tuple[str, ...] = ()
    #: Facts only the application knows (``place``: a path of codes, nearest
    #: first; empty when unknown). A name the wiring already sends is refused.
    extra_facts: Mapping[str, object] = field(default_factory=dict)


RERUN_MODES = ("any_update", "facts")

#: The names the wiring itself sends to the rules (the condition shape, 7).
WIRED_FACTS = ("priority", "category", "channel", "status", "team", "tags")


def category_of(path: Sequence[str]) -> str | None:
    """The category a time target is matched on: the LAST code of the path (the
    top of the tree)."""
    return path[-1] if path else None


def subcategory_of(path: Sequence[str]) -> str | None:
    """The second-level category: the FIRST code, when the path has two."""
    return path[0] if len(path) == 2 else None


def _plain(value: object) -> object:
    """Plain text or a list of plain text, never a UUID, tuple or set."""
    if isinstance(value, str) or value is None:
        return value
    if isinstance(value, tuple | list | set | frozenset):
        items = sorted(value, key=str) if isinstance(value, set | frozenset) else value
        return [str(v) for v in items]
    return str(value)


@dataclass(frozen=True, slots=True)
class PlaceCode:
    """One code of a place and the level it is at. Plain text is refused: only
    the level says what may be kept."""

    code: str
    level: str


def rule_facts(
    facts: TicketFacts,
    *,
    place_levels: Sequence[str] = ("country", "state", "lga", "finer"),
    place_levels_kept: Sequence[str] = ("country", "state", "lga"),
) -> dict[str, object]:
    """THE one place that says what the assignment rules are told about a
    ticket. Read once per save, before the first rule. Every fact is plain text
    or a list of plain text; ``None`` and empty values are not sent; an
    application fact that reuses a wired name is refused. A ``place`` is a
    sequence of ``PlaceCode`` (nearest first); only the codes whose level is
    kept are sent. An unknown level, or a code without a level, is refused."""
    clash = sorted(set(facts.extra_facts) & set(WIRED_FACTS))
    if clash:
        raise FlowMisconfigured(f"extra facts reuse wired names: {', '.join(clash)}")
    sent: dict[str, object] = {
        "priority": facts.priority,
        "category": list(facts.category_path),
        "channel": facts.channel,
        "status": facts.status,
        "team": str(facts.team_id) if facts.team_id else None,
        "tags": list(facts.tags),
        **{k: _plain(v) for k, v in facts.extra_facts.items() if k != "place"},
    }
    if "place" in facts.extra_facts:
        sent["place"] = _kept_place(
            facts.extra_facts["place"], place_levels, place_levels_kept
        )
    return {k: v for k, v in sent.items() if v is not None and v != "" and v != []}


def _kept_place(place: object, levels: Sequence[str], kept: Sequence[str]) -> list[str]:
    if not isinstance(place, (list, tuple)):
        raise FlowMisconfigured("a place is a sequence of PlaceCode")
    out: list[str] = []
    for item in place:
        if not isinstance(item, PlaceCode):
            raise FlowMisconfigured("a place code needs its level (PlaceCode)")
        if item.level not in levels:
            raise FlowMisconfigured(f"unknown place level {item.level!r}")
        if item.level in kept:
            out.append(item.code)
    return out


def standard_facts(
    priorities: Sequence[str], *, place: bool = True
) -> tuple[Fact, ...]:
    """The facts a ticket subject kind declares to the rules (condition shape,
    section 7). The application passes its own priority words."""
    facts = [
        Fact("priority", "Priority", "enum", values=tuple(priorities)),
        Fact("category", "Category", "category"),
        Fact("channel", "Channel", "string"),
        Fact("status", "Status", "string"),
        Fact("team", "Team", "uuid"),
        Fact("tags", "Tags", "string", many=True),
    ]
    if place:
        facts.append(Fact("place", "Place", "place"))
    return tuple(facts)


def subject_kind(
    code: str,
    *,
    priorities: Sequence[str],
    roles: Sequence[str],
    single_roles: Sequence[str] = ("assignee",),
    uncleared_roles: Sequence[str] = (),
    place: bool = True,
) -> SubjectKind:
    """The workforce subject kind for a ticket-like subject, with every role it
    has declared (the assignee role always among them), so a rule naming a role
    the subject lacks is refused as a typing mistake. Every kind the
    application registers should come from here or declare the same."""
    every = frozenset(roles) | {"assignee"}
    for name, group in (("single", single_roles), ("uncleared", uncleared_roles)):
        extra = set(group) - every
        if extra:
            raise FlowMisconfigured(
                f"{name} roles not among the roles: {sorted(extra)}"
            )
    return SubjectKind(
        code,
        facts=standard_facts(priorities, place=place),
        single_roles=frozenset(single_roles),
        uncleared_roles=frozenset(uncleared_roles),
        roles=every,
    )


def round_of(facts: TicketFacts) -> int:
    """The ticket's round, which names a clock round and a rating cycle. The
    one place that says how it is counted: the ticket's own close count."""
    return max(1, facts.closes or 1)


@dataclass(frozen=True, slots=True)
class AppFacts:
    """What only the application knows about a ticket: who the customer is, as
    the rating asks them, and where the ticket is (``place``: its codes with their
    levels, nearest first; empty when unknown)."""

    requester_ref: str | None = None
    requester_label: str | None = None
    place: tuple[PlaceCode, ...] = ()


@runtime_checkable
class AppFactsPort(Protocol):
    def app_facts_of(
        self, db: Session, scope: TenantScope, ticket_id: UUID
    ) -> AppFacts: ...


@runtime_checkable
class WakePort(Protocol):
    """``None`` clears. A hint: ``run_due`` heals a lost wake."""

    def wake_at(
        self, db: Session, scope: TenantScope, purpose: str, at: datetime | None
    ) -> None: ...


@runtime_checkable
class ParticipantPort(Protocol):
    """Who watches a subject, as ``(target_kind, target_ref)`` pairs."""

    def watchers_for(
        self, db: Session, scope: TenantScope, subject_type: str, subject_id: UUID
    ) -> Sequence[tuple[str, str]]: ...


@dataclass(frozen=True, slots=True)
class Fault:
    """A soft part that failed and waits for its retry. Ids and codes only:
    ``code`` is the name of the failure's class, never its message."""

    kind: str
    subject_id: UUID
    key: str
    code: str
    attempts: int
    next_try_at: datetime
    payload: Mapping[str, str | int | bool | None] = field(default_factory=dict)
    #: Set when the part failed ``max_fault_attempts`` times. A given-up fault
    #: stays on the list for staff and is never returned by ``due``.
    given_up: bool = False
    #: Since when the ticket has been held by another save at every try; None
    #: when it was not. Attempts do not go up while a ticket is only held.
    busy_since: datetime | None = None


@runtime_checkable
class FaultPort(Protocol):
    """The application's durable list of failed soft parts, kept in the same
    transaction as the ticket change. A fault is visible to staff there and is
    retried by ``run_due``; one key holds one fault."""

    def record(self, db: Session, scope: TenantScope, fault: Fault) -> None: ...

    def due(
        self, db: Session, scope: TenantScope, now: datetime, limit: int
    ) -> Sequence[Fault]:
        """Faults whose time has come, never a given-up one."""
        ...

    def settle(self, db: Session, scope: TenantScope, key: str) -> None: ...

    def earliest_retry(self, db: Session, scope: TenantScope) -> datetime | None:
        """The earliest ``next_try_at`` of any fault still waiting (never a
        given-up one), whether or not it is due; None when there is none. The
        wake is the sooner of this and the clocks' next check."""
        ...


@dataclass(frozen=True, slots=True)
class FlowPorts:
    #: None means no assignment rules are used in this deployment.
    assignment: AssignmentPorts | None
    facts: AppFactsPort
    wake: WakePort
    participants: ParticipantPort
    faults: FaultPort

    def __post_init__(self) -> None:
        for name, protocol in (
            ("facts", AppFactsPort),
            ("wake", WakePort),
            ("participants", ParticipantPort),
            ("faults", FaultPort),
        ):
            if not isinstance(getattr(self, name), protocol):
                raise FlowMisconfigured(f"{name} must implement {protocol.__name__}")
        if self.assignment is not None and not isinstance(
            self.assignment, AssignmentPorts
        ):
            raise FlowMisconfigured("assignment must be workforce's AssignmentPorts")


@dataclass(frozen=True, slots=True)
class DueRun:
    """What one pass of ``run_due`` did. Each count is one separate piece of
    work in its own transaction."""

    clocks_late: int = 0
    clocks_warned: int = 0
    clocks_failed: int = 0
    retried: int = 0
    still_failing: int = 0
    ratings_expired: int = 0
    #: Retries that found the ticket had moved on and did nothing.
    dropped: int = 0
    #: Faults that reached the attempt limit in this pass (reported once).
    given_up: int = 0
    #: Retries left for the next run because a ticket was held by another save.
    busy: int = 0
    #: Of those, the ones held for longer than ``busy_report_after_seconds``.
    busy_long: int = 0
    next_check_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class BulkRun:
    """What a bulk request did, one save per ticket."""

    changed: tuple[UUID, ...] = ()
    unchanged: tuple[UUID, ...] = ()
    failed: tuple[tuple[UUID, str], ...] = ()
    #: Held by another save at the time; left for the next request.
    busy: tuple[UUID, ...] = ()
    #: Ids that are no ticket of this tenant; listed apart, never retried.
    missing: tuple[UUID, ...] = ()


__all__ = [
    "FAULT_KINDS",
    "HARD_STEPS",
    "LOCK_ORDER",
    "RERUN_MODES",
    "SOFT_STEPS",
    "STEPS",
    "WIRED_FACTS",
    "AppFacts",
    "AppFactsPort",
    "BulkRun",
    "DueRun",
    "Fault",
    "FaultKind",
    "FaultPort",
    "FlowConfig",
    "FlowError",
    "FlowMisconfigured",
    "FlowPorts",
    "ParticipantPort",
    "PlaceCode",
    "TicketFacts",
    "WakePort",
    "category_of",
    "round_of",
    "rule_facts",
    "standard_facts",
    "subcategory_of",
    "subject_kind",
]
