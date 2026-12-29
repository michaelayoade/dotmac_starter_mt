"""Pure commands, filters and refusals for the ticket core (no persistence)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Final, Literal
from uuid import UUID

from dotmac_kernel.exceptions import BadRequestError, ConflictError

from dotmac_ticketing.lifecycle import Channel, Priority, Status, TransitionError

if TYPE_CHECKING:
    from sqlalchemy import Select

#: Whether the acting person holds a permission, by code (the application asks
#: its own rights system). Never consulted for trusted actors.
EVENT_COMMENTED = "ticketing.comment.added"
EVENT_ASSIGNED = "ticketing.ticket.assigned"
#: Declared by the builders that emit them (T2 merge, T4 confirmation); a gate
#: refuses a manifest event type that nothing emits.
EVENT_MERGED = "ticketing.ticket.merged"
EVENT_CONFIRMATION_ASKED = "ticketing.ticket.confirmation_asked"
EVENT_CONFIRMATION_SETTLED = "ticketing.ticket.confirmation_settled"

Holds = Callable[[str], bool]
ActorKind = Literal["staff", "customer", "employee", "system", "rule", "import"]
ACTOR_KINDS: Final[frozenset[str]] = frozenset(
    {"staff", "customer", "employee", "system", "rule", "import"}
)
#: Kinds that ask for help without the work permission: they may open a ticket
#: and reply in public, nothing else (see actions.py).
REQUESTER_KINDS: Final[frozenset[str]] = frozenset({"customer", "employee"})
#: Kinds the application itself vouches for (a timer, an assignment rule, an
#: import run): no person's permission is consulted for them. See actions.py.
TRUSTED_KINDS: Final[frozenset[str]] = frozenset({"system", "rule", "import"})
SourceKind = Literal["person", "rule"]
SOURCES: Final[frozenset[str]] = frozenset({"person", "rule"})
PartyKind = Literal["staff", "customer", "employee", "email"]


class StaleTicketVersion(ConflictError):
    """The ticket changed since the caller read it (`expected_version` is stale)."""


class ChosenByPerson(ConflictError):
    """A rule or system actor tried to replace what a person chose (an assignee,
    a team or a role). Only this conflict is the "a person's choice stands" case."""


class TicketNotAssignable(BadRequestError):
    """The application says this person cannot be given a ticket now."""


class MoveRefused(BadRequestError):
    """The application's guard refused this move for now."""


class MergeRefused(BadRequestError, TransitionError):
    """This ticket may not become merged from where it stands."""


class _Unset:
    """Marks a `TicketEdit` field the caller did not provide (None clears)."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "UNSET"

    def __bool__(self) -> bool:
        return False


UNSET: Final = _Unset()


@dataclass(frozen=True, slots=True)
class TicketActor:
    """Who is acting, as one typed value used by every command and every line.

    * ``staff``: a person who works tickets; ``party_id`` is required.
    * ``customer`` or ``employee``: someone who asks for help without the work
      permission; ``party_id`` or, for a requester known only by address, ``email``.
    * ``system`` (a timer or the application), ``rule`` (an assignment or
      automation rule) and ``import`` (a data import): no person. ``ref`` names
      the timer, rule or import run (an id or a code, never text a person typed).
    """

    kind: ActorKind
    party_id: UUID | None = None
    ref: str | None = None
    email: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in ACTOR_KINDS:
            raise ValueError(f"unknown actor kind {self.kind!r}")
        if self.kind == "staff" and self.party_id is None:
            raise ValueError("a staff actor needs a party id")
        if self.kind in REQUESTER_KINDS and self.party_id is None and not self.email:
            raise ValueError(
                f"a {self.kind} actor needs a party id or an e-mail address"
            )
        if self.kind in TRUSTED_KINDS and (self.party_id or self.email):
            raise ValueError(f"a {self.kind} actor is not a person")

    @classmethod
    def staff(cls, party_id: UUID) -> TicketActor:
        return cls("staff", party_id)

    @property
    def trusted(self) -> bool:
        return self.kind in TRUSTED_KINDS


@dataclass(frozen=True, slots=True)
class RequesterProof:
    """The application's statement that this requester owns this ticket.

    The core holds no identity table, so it cannot know that the customer who
    replies is the customer the ticket belongs to. The APPLICATION must prove it
    (a portal session, a signed link, a matched sender address) and hand the
    proof to every command a requester runs on an existing ticket. A requester
    actor without a proof for exactly this ticket and this actor is refused.
    Never build one from a value the requester typed.
    """

    ticket_id: UUID
    actor: TicketActor


@dataclass(frozen=True, slots=True)
class RequesterScope:
    """The application's statement of WHICH tickets a requester may see: for a
    list, where `RequesterProof` names only one ticket.

    ``party_id`` is the requester's party reference if there is one;
    ``party_ids`` are the further references the application states the requester
    stands for right now (in Sub a customer is subscriber, account and person; a
    reseller has several customers). The set is ``party_id`` plus ``party_ids``;
    an empty set never means "everything", it matches no ticket that names a
    party. A reference the requester has lost is simply not in the set.
    ``verified_emails`` are the addresses the application has itself verified for
    this requester (empty by default; never an address the requester typed).

    The rule, for this type and for a proof: the party id decides. An address
    counts only for a ticket with no party reference at all, and only if it is in
    the verified list (compared without case)."""

    actor: TicketActor
    party_id: UUID | None = None
    verified_emails: tuple[str, ...] = ()
    party_ids: tuple[UUID, ...] = ()

    def __post_init__(self) -> None:
        # A blank address would match every ticket with a blank address: drop it.
        clean = tuple(e.strip() for e in self.verified_emails if e and e.strip())
        object.__setattr__(self, "verified_emails", clean)

    @property
    def parties(self) -> frozenset[UUID]:
        """Every party reference this scope covers."""
        found = set(self.party_ids)
        if self.party_id is not None:
            found.add(self.party_id)
        return frozenset(found)

    def owns(self, ticket_party_id: UUID | None, ticket_email: str | None) -> bool:
        """True when this scope covers a ticket with these requester fields."""
        if ticket_party_id is not None:
            return ticket_party_id in self.parties
        wanted = (ticket_email or "").strip().casefold()
        if not wanted:
            return False
        return any(
            wanted == e.strip().casefold() for e in self.verified_emails if e.strip()
        )


@dataclass(frozen=True, slots=True)
class CreateTicket:
    """A new ticket. Fields left empty stay out of the idempotency fingerprint,
    so a caller that never sets them keeps the fingerprint it always had.

    The requester is not always a customer: ``requester_kind`` says whether
    ``requested_by_id`` is a customer, an employee or staff, or whether only
    ``requester_email`` is known."""

    title: str
    description: str | None = None
    #: Left empty, the category may fill it; without one it is medium.
    priority: Priority | None = None
    channel: Channel | None = None
    requested_by_id: UUID | None = None
    assigned_to_id: UUID | None = None
    assigned_team_id: UUID | None = None
    #: Who chose the assignee: a person or an assignment rule.
    assignment_source: SourceKind = "person"
    due_at: datetime | None = None
    tags: tuple[str, ...] | None = None
    #: The category's code (the deepest level chosen); the parent is read from it.
    category_code: str | None = None
    links: tuple[LinkRef, ...] = ()
    people: tuple[PersonRole, ...] = ()
    #: A silent ticket: tells observers ``quiet`` (imports, internal notes).
    quiet: bool = False
    #: Whether the description is hidden from the requester. None = the tenant's
    #: setting.
    description_internal: bool | None = None
    requester_kind: PartyKind | None = None
    requester_email: str | None = None
    opener_kind: str | None = None
    contact_name: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    contact_address: str | None = None
    #: The original opening date, for a ticket that is taken in from elsewhere.
    opened_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class TicketEdit:
    """Fields `update_ticket` may change. Status and assignee have own commands."""

    title: str | _Unset = UNSET
    description: str | _Unset | None = UNSET
    priority: Priority | _Unset = UNSET
    channel: Channel | _Unset | None = UNSET
    due_at: datetime | _Unset | None = UNSET
    tags: tuple[str, ...] | _Unset | None = UNSET
    category_code: str | _Unset | None = UNSET
    #: A rule may change a priority staff chose only where it says so.
    replace_chosen: bool = False


@dataclass(frozen=True, slots=True)
class TicketFilter:
    statuses: frozenset[Status] | None = None
    open_only: bool = False
    priorities: frozenset[Priority] | None = None
    assigned_to_id: UUID | None = None
    unassigned: bool = False
    text: str | None = None
    #: A SELECT of ticket ids (for example a customer's tickets). Always combined
    #: with the tenant predicate, never used instead of it.
    ids: Select | None = None
    #: A category and every category below it.
    category_code: str | None = None
    team_id: UUID | None = None
    #: Teams the viewer belongs to (the "my teams" filter).
    team_ids: frozenset[UUID] | None = None
    person_role: tuple[str, UUID] | None = None
    due_before: datetime | None = None
    reopened: bool | None = None
    has_relation: bool | None = None
    link: LinkRef | None = None


@dataclass(frozen=True, slots=True)
class MoveVerdict:
    """The guard's answer. Both parts are stated: there is no default verdict.
    ``reason`` is a code the application understands."""

    allowed: bool
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class MoveRequest:
    """What the guard is asked: one object per call."""

    ticket_id: UUID
    current: Status
    target: Status
    reason: str | None
    actor: TicketActor


class _NoGuard:
    """The explicit answer "this application has no guard"."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "NO_GUARD"


NO_GUARD: Final = _NoGuard()


@dataclass(frozen=True, slots=True)
class AssignableQuery:
    text: str | None = None
    limit: int = 50
    team_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class AssignCheck:
    """May this person (and team) be given this ticket? One object per call."""

    person_id: UUID | None  #: only when the person is being changed
    team_id: UUID | None  #: only when the team is being changed
    ticket_id: UUID | None
    actor: TicketActor
    source: SourceKind = "person"


@dataclass(frozen=True, slots=True)
class TeamQuery:
    text: str | None = None
    limit: int = 50


@dataclass(frozen=True, slots=True)
class TeamMembersQuery:
    team_id: UUID
    limit: int = 200


@dataclass(frozen=True, slots=True)
class NameRequest:
    """Names for ids of one kind. Staff, customers and employees are kept apart
    (an application may hold them in different directories); a ``team`` is a
    team."""

    kind: Literal["staff", "customer", "employee", "team"]
    ids: tuple[UUID, ...]


@dataclass(frozen=True, slots=True)
class AssignablePerson:
    party_id: UUID
    display_name: str
    email: str | None


@dataclass(frozen=True, slots=True)
class FieldChange:
    before: str | None
    after: str | None


@dataclass(frozen=True, slots=True)
class ReplyMade:
    """A comment was added. Ids and flags only, never its text."""

    comment_id: UUID
    is_internal: bool
    author_kind: str


@dataclass(frozen=True, slots=True)
class TicketFacts:
    """The ticket as it is after a change, for observers (a rule engine, a clock).
    Staff-only: customer-facing events never carry these."""

    status: str
    priority: str
    channel: str | None
    assigned_team_id: UUID | None
    assigned_to_id: UUID | None
    tags: tuple[str, ...]
    #: Category codes from the ticket's category up, nearest first.
    category_path: tuple[str, ...]
    requested_by_id: UUID | None


@dataclass(frozen=True, slots=True)
class TicketChange:
    """One saved change to a ticket, handed to the application inside the same
    save. A field that did not change is ``None``. Everything a clock, a rule
    re-run or a survey needs to decide: when, who, which version, and the
    before and after of status, reason, priority, due date, team, person and the
    lists a ticket is classified by. A reply (the first response, for a clock)
    arrives as a change with ``command="reply"`` and ``reply`` set; nothing else
    in it changed."""

    ticket_id: UUID
    at: datetime
    actor: TicketActor
    version: int
    command: str
    status: FieldChange | None = None
    reason: FieldChange | None = None
    priority: FieldChange | None = None
    team: FieldChange | None = None
    person: FieldChange | None = None
    due_at: FieldChange | None = None
    #: The category's code before and after (one list, up to two levels).
    category: FieldChange | None = None
    channel: FieldChange | None = None
    reply: ReplyMade | None = None
    #: True for the change that opened the ticket.
    created: bool = False
    #: A silent change (an import, a silent ticket): the wiring does nothing for it.
    quiet: bool = False
    #: The ticket this one was merged into, on the change that merged it.
    merged_into: UUID | None = None
    #: The confirmation moved: state before and after (codes).
    confirmation: FieldChange | None = None
    #: The ticket's own close count after this change: the round. It is raised in
    #: the same save as the status change that finishes the ticket (resolved or
    #: closed from a working or waiting status); a ticket needs no clock for it.
    close_count: int = 0
    #: True when this change took a resolved or closed ticket back to work.
    reopened: bool = False
    #: The tags before and after, each as the sorted tags joined by a comma, so
    #: an observer sees a tag change. (Staff-only: customer-facing events carry
    #: no tags.)
    tags: FieldChange | None = None
    #: The ticket's facts after this change.
    after: TicketFacts | None = None


# ── links, people, categories, reasons, settings ────────────────────────────


@dataclass(frozen=True, slots=True)
class LinkRef:
    """What a ticket is about: a kind and exactly one of an id or a short text."""

    kind: str
    ref_id: UUID | None = None
    ref_text: str | None = None
    label: str | None = None

    def __post_init__(self) -> None:
        if (self.ref_id is None) == (self.ref_text is None):
            raise ValueError("a link has exactly one of ref_id and ref_text")
        if self.ref_text is not None:  # one stored form; blank becomes empty
            object.__setattr__(self, "ref_text", " ".join(self.ref_text.split()))


@dataclass(frozen=True, slots=True)
class LinkKind:
    """A link kind the application declares: held by the module (a row in the
    module's own link table) or held by the application (answered by the link
    port, so no value lives twice)."""

    code: str
    label: str
    held_by: Literal["module", "app"] = "module"


@dataclass(frozen=True, slots=True)
class PersonRole:
    role: str
    person_id: UUID
    #: Who put the person on: ``person``, ``rule`` or ``import``. Filled by reads
    #: for staff use only (never a customer view); ignored when writing; not part
    #: of equality.
    source: str | None = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class FileRef:
    file_id: UUID


@dataclass(frozen=True, slots=True)
class SaveCategory:
    """One category. ``parent_code`` makes it a second-level one (two levels at
    most). The hours are shown and edited with the category but STORED once, as
    targets in the clock module."""

    code: str
    name: str
    parent_code: str | None = None
    description: str | None = None
    colour: str | None = None
    icon: str | None = None
    position: int = 0
    default_priority: Priority | None = None
    default_team_id: UUID | None = None
    active: bool = True
    response_hours: int | None = None
    resolution_hours: int | None = None
    #: ``None``: as it is (a new one does not count).
    counts_as_complaint: bool | None = None
    #: Which statuses stop the deadline clock. ``None``: as it is (a new one
    #: stops while waiting for the customer only).
    stops_waiting: bool | None = None
    stops_on_hold: bool | None = None
    stops_pending: bool | None = None


@dataclass(frozen=True, slots=True)
class NeededLinkGroup:
    """A ticket of the category needs at least one of these link kinds. A kind
    alone in its group is simply required."""

    kinds: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CategoryView:
    id: UUID
    code: str
    name: str
    parent_code: str | None
    colour: str | None
    icon: str | None
    position: int
    default_priority: str | None
    default_team_id: UUID | None
    active: bool
    version: int
    needed: tuple[NeededLinkGroup, ...] = ()
    children: tuple[CategoryView, ...] = ()


@dataclass(frozen=True, slots=True)
class CategorySaved:
    """A category was added, changed or retired. The shared wiring writes the
    hours to the clock module by ``category_id`` (the reference) when it hears
    this; the hours are not stored in ticketing. Ids, codes and numbers only."""

    category_id: UUID
    code: str
    parent_code: str | None
    change: Literal["added", "changed", "retired"]
    active: bool
    version: int
    response_hours: int | None = None
    resolution_hours: int | None = None
    #: the hours are to be kept as given even when both are none
    hours_said: bool = False
    #: the hours of this priority alone; ``None`` for the category's own
    priority: str | None = None


class MissingNeededLinks(BadRequestError):
    """The category needs links the ticket does not have. ``groups`` names the
    kinds still missing (one kind of each group is enough)."""

    def __init__(self, groups: tuple[NeededLinkGroup, ...]) -> None:
        self.groups = groups
        wanted = "; ".join(" or ".join(g.kinds) for g in groups)
        super().__init__(f"this category needs a link of kind: {wanted}")


@dataclass(frozen=True, slots=True)
class SaveReason:
    """A reason that may be given with a status move, as tenant data."""

    code: str
    label: str
    statuses: tuple[Status, ...]
    position: int = 0
    active: bool = True


@dataclass(frozen=True, slots=True)
class DuplicateWeights:
    title_exact: int = 25
    title_similar: int = 15
    text_exact: int = 20
    text_similar: int = 10
    category: int = 15
    shared_tag: int = 4
    shared_tag_max: int = 10
    active: int = 10
    links: tuple[tuple[str, int], ...] = ()
    #: Link kinds where a DIFFERENT value on both tickets rules the candidate out
    #: (a base station, an infrastructure item). Must also be weighted to score.
    exclusive: tuple[str, ...] = ()
    #: Link kinds whose shared value only counts when the title or the text is
    #: also similar (so two different faults on one cabinet are not duplicates).
    similar_required: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TicketSettings:
    """One row per tenant. ``version`` is the retry/compare value."""

    #: The company's choices for the facts a regulator's return asks, each one
    #: text with commas; empty: the fact is not asked.
    return_levels: str = ""
    #: The levels at which the regulator's reference must be there.
    return_reference_levels: str = ""
    return_languages: str = ""
    return_devices: str = ""
    #: A customer may report a fault from the portal.
    portal_reports: bool = True
    confirmation_enabled: bool = False
    confirmation_hours: int = 24
    auto_confirm: bool = True
    confirmation_link_hours: int = 24
    waiting_reason_required: bool = True
    #: Which waiting statuses stop the clock of a ticket with no category.
    stops_waiting: bool = True
    stops_on_hold: bool = False
    stops_pending: bool = False
    cancel_reason_required: bool = True
    category_required: Literal["never", "requesters", "always"] = "never"
    description_internal_default: bool = True
    duplicate_warn: int = 55
    duplicate_likely: int = 80
    duplicate_candidates: int = 20
    duplicate_shown: int = 5
    duplicate_block: bool = False
    duplicate_weights: DuplicateWeights = DuplicateWeights()
    bulk_limit: int = 100
    #: Status codes switched off for this tenant: they cannot be chosen any more,
    #: but tickets that have one stay visible, countable and movable out of it.
    #: The statuses the module itself needs cannot be listed (see settings).
    disabled_statuses: tuple[str, ...] = ()
    #: The channel given to a ticket opened without one (None: none, as before).
    default_channel: str | None = None
    #: Tenant wording for declared reasons: ((code, short label), ...).
    reason_labels: tuple[tuple[str, str], ...] = ()
    version: int = 1


# ── related tickets, bulk, duplicates ───────────────────────────────────────

#: The one relation kind the core itself knows. At most one per ticket.
MERGED_INTO: Final = "merged_into"


@dataclass(frozen=True, slots=True)
class MergeResult:
    source_id: UUID
    into_id: UUID
    into_version: int
    moved: tuple[tuple[str, int], ...]  #: (what, how many)


@dataclass(frozen=True, slots=True)
class BulkChange:
    """One change applied to many tickets. Fields left as UNSET stay."""

    status: Status | _Unset = UNSET
    reason: str | _Unset | None = UNSET
    priority: Priority | _Unset = UNSET
    assignee_id: UUID | _Unset | None = UNSET
    team_id: UUID | _Unset | None = UNSET
    category_code: str | _Unset | None = UNSET
    add_tags: tuple[str, ...] = ()
    remove_tags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BulkRow:
    ticket_id: UUID
    version: int
    #: Fields that would change, or the code of the refusal.
    changes: tuple[str, ...] = ()
    refused: str | None = None
    #: In a result: the change was made. A row with ``refused`` set was skipped,
    #: and the code says why (``no_change`` when there was nothing to do).
    done: bool = False


@dataclass(frozen=True, slots=True)
class BulkPreview:
    preview_key: str
    rows: tuple[BulkRow, ...]


@dataclass(frozen=True, slots=True)
class BulkResult:
    rows: tuple[BulkRow, ...]


@dataclass(frozen=True, slots=True)
class DuplicateProbe:
    title: str
    description: str | None = None
    category_code: str | None = None
    tags: tuple[str, ...] = ()
    links: tuple[LinkRef, ...] = ()
    exclude_ticket_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class DuplicateMatch:
    ticket_id: UUID
    score: int
    reasons: tuple[str, ...]
    likely: bool


# ── conversation and confirmation ───────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class MentionTarget:
    """Exactly one of a person or a team."""

    person_id: UUID | None = None
    team_id: UUID | None = None

    def __post_init__(self) -> None:
        if (self.person_id is None) == (self.team_id is None):
            raise ValueError("a mention targets exactly one of a person or a team")


ConfirmationState = Literal[
    "asked", "confirmed", "disputed", "auto_confirmed", "withdrawn"
]
ConfirmationVia = Literal["staff", "customer", "link", "timer"]
CONFIRMATION_STATES: Final[frozenset[str]] = frozenset(
    {"asked", "confirmed", "disputed", "auto_confirmed", "withdrawn"}
)


@dataclass(frozen=True, slots=True)
class ConfirmationView:
    ticket_id: UUID
    round: int
    state: ConfirmationState
    asked_at: datetime
    due_at: datetime | None
    settled_at: datetime | None
    settled_via: str | None
    note: str | None
    #: The one-time link token, only on the call that asked (never stored; only
    #: its digest is).
    token: str | None = None


# ── taking tickets in from elsewhere (original ids and dates, silent) ───────


@dataclass(frozen=True, slots=True)
class ImportTicket:
    id: UUID
    #: None (a source column that can be empty) is refused and listed.
    number: str | None
    title: str
    status: Status
    priority: Priority
    created_at: datetime
    updated_at: datetime
    description: str | None = None
    category_code: str | None = None
    requested_by_id: UUID | None = None
    requester_kind: PartyKind | None = None
    requester_email: str | None = None
    assigned_to_id: UUID | None = None
    assigned_team_id: UUID | None = None
    due_at: datetime | None = None
    resolved_at: datetime | None = None
    closed_at: datetime | None = None
    status_reason: str | None = None
    channel: Channel | None = None
    tags: tuple[str, ...] | None = None
    opened_at: datetime | None = None
    links: tuple[LinkRef, ...] = ()
    people: tuple[PersonRole, ...] = ()
    #: Whether the description is hidden from the requester. None keeps the
    #: module's default; a source whose customers see their descriptions says
    #: ``False`` for every ticket.
    description_internal: bool | None = None
    contact_name: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    contact_address: str | None = None
    resolution_text: str | None = None
    #: Who opened it, kept as given (``opener_kind`` stays ``import`` when empty).
    opened_by_id: UUID | None = None
    opener_kind: str | None = None
    #: How many times the source finished the ticket (its round). Left empty, a
    #: resolved or closed ticket counts 1 and any other 0; a reopened ticket
    #: should say how many finishes it had, or its next finish repeats a round.
    close_count: int | None = None


@dataclass(frozen=True, slots=True)
class ImportComment:
    id: UUID
    ticket_id: UUID
    body: str
    is_internal: bool
    created_at: datetime
    author_id: UUID | None = None
    author_kind: str | None = None
    author_email: str | None = None
    author_code: str | None = None
    edited_at: datetime | None = None
    edited_by_id: UUID | None = None
    #: A removed comment (a source's inactive flag) stays removed.
    deleted_at: datetime | None = None
    deleted_by_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class ImportMention:
    """A mention kept as it was: ids and dates, no notice. Exactly one target."""

    comment_id: UUID
    ticket_id: UUID
    added_at: datetime
    person_id: UUID | None = None
    team_id: UUID | None = None
    removed_at: datetime | None = None

    def __post_init__(self) -> None:
        if (self.person_id is None) == (self.team_id is None):
            raise ValueError("a mention targets exactly one of a person or a team")


@dataclass(frozen=True, slots=True)
class ImportChange:
    id: UUID
    ticket_id: UUID
    field: str
    effective_at: datetime
    old_value: str | None = None
    new_value: str | None = None
    reason: str | None = None
    actor_id: UUID | None = None
    actor_kind: str = "import"
    #: The source's own order of the ticket's lines (1, 2, 3 ...), kept as the
    #: line's place, so lines at one instant read the same on every import. One
    #: per line, different within a ticket; missing or repeated is refused.
    order: int | None = None


@dataclass(frozen=True, slots=True)
class ImportConfirmation:
    ticket_id: UUID
    round: int
    state: ConfirmationState
    asked_at: datetime
    settled_at: datetime | None = None
    settled_via: str | None = None
    note: str | None = None
    asked_by_id: UUID | None = None
    due_at: datetime | None = None
    settled_by_kind: str | None = None
    settled_by_id: UUID | None = None
    #: SHA-256 of the one-time link already sent (hex), so links keep working.
    token_digest: str | None = None
    token_expires_at: datetime | None = None
    token_opened_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ImportRelation:
    ticket_id: UUID
    other_id: UUID
    kind: str
    at: datetime
    reason: str | None = None
    #: Who made the relation, kept as given (``import`` when empty).
    actor_kind: str | None = None
    actor_id: UUID | None = None


__all__ = [
    "ACTOR_KINDS",
    "CONFIRMATION_STATES",
    "MERGED_INTO",
    "NO_GUARD",
    "REQUESTER_KINDS",
    "SOURCES",
    "TRUSTED_KINDS",
    "UNSET",
    "ActorKind",
    "AssignCheck",
    "AssignablePerson",
    "AssignableQuery",
    "BulkChange",
    "BulkPreview",
    "BulkResult",
    "BulkRow",
    "CategorySaved",
    "TicketFacts",
    "CategoryView",
    "ConfirmationState",
    "ConfirmationVia",
    "ConfirmationView",
    "CreateTicket",
    "DuplicateMatch",
    "DuplicateProbe",
    "DuplicateWeights",
    "FieldChange",
    "FileRef",
    "Holds",
    "ImportChange",
    "ImportComment",
    "ImportConfirmation",
    "ImportMention",
    "ImportRelation",
    "ImportTicket",
    "LinkKind",
    "LinkRef",
    "MentionTarget",
    "MergeRefused",
    "MergeResult",
    "MissingNeededLinks",
    "MoveRefused",
    "MoveRequest",
    "MoveVerdict",
    "NameRequest",
    "NeededLinkGroup",
    "PartyKind",
    "PersonRole",
    "ReplyMade",
    "RequesterProof",
    "RequesterScope",
    "SaveCategory",
    "SaveReason",
    "SourceKind",
    "StaleTicketVersion",
    "TeamMembersQuery",
    "TeamQuery",
    "TicketActor",
    "TicketChange",
    "TicketEdit",
    "TicketFilter",
    "ChosenByPerson",
    "TicketNotAssignable",
    "TicketSettings",
]
