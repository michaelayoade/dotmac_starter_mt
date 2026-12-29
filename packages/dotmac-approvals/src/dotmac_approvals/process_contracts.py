"""The typed process contract: what a business module declares, what an
organisation's admin configures, and what comes back.

- The business module (through the package that joins it to this one) declares a
  `ProcessDeclaration`: which facts exist, who counts as the item's own people,
  which commands a finished run allows and what an approver must hold.
- The admin sets `ProcessSettings` and publishes versions of a `Definition`.
- The module never performs the act. It returns a `Clearance` and the owner
  calls its own command in the same transaction (ADR-0026).

Two step kinds only, approval and task.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Protocol
from uuid import UUID

from dotmac_approvals.conditions import (
    Condition,
    Fact,
    FactKind,
    FactValue,
    Operator,
    loaded_value,
    stored_value,
)
from dotmac_approvals.contracts import ApprovalError, PermissionCheck

#: Declared on the manifest; checked inside the commands.
MANAGE_SETTINGS_PERMISSION = "approvals.process.manage_settings"
PUBLISH_PERMISSION = "approvals.process.publish"
MANAGE_RUNS_PERMISSION = "approvals.run.manage"
MANAGE_DELEGATIONS_PERMISSION = "approvals.delegation.manage"
MANAGE_LIMITS_PERMISSION = "approvals.authority_limit.manage"

#: The own-person name that is always the submitter.
SUBMITTER = "submitter"


class InvalidDefinition(ApprovalError):
    """A definition fails its publish checks."""


class RunRefused(ApprovalError):
    """The run or step is not in a state that accepts this command."""


class RunNotFound(ApprovalError):
    """No such run for this tenant."""


class StepKind(StrEnum):
    APPROVAL = "approval"
    TASK = "task"


class WhoKind(StrEnum):
    PERSON = "person"
    ROLE = "role"
    LINE_MANAGER = "line_manager"
    #: The first manager up the chain who may approve the item's amount.
    MANAGER_WITH_AUTHORITY = "manager_with_authority"
    #: A person named on the item itself, at submission.
    CHOSEN = "chosen"


class RunState(StrEnum):
    OPEN = "open"
    COMPLETED = "completed"
    REJECTED = "rejected"
    SENT_BACK = "sent_back"
    CANCELLED = "cancelled"


class StepState(StrEnum):
    WAITING = "waiting"
    OPEN = "open"
    DONE = "done"
    SKIPPED = "skipped"


class Basis(StrEnum):
    """Why an item is clear. `NOT_NEEDED` is recorded so it can be told apart
    from somebody having skipped the process."""

    APPROVED = "approved"
    NOT_NEEDED = "not_needed"
    #: All of the item's amount had been approved before.
    ALREADY_APPROVED = "already_approved"


class AboveApproved(StrEnum):
    """What happens to an item above the amount approved for it before."""

    APPROVE_AGAIN = "approve_again"
    REFUSE = "refuse"
    #: Treated like an item within that amount.
    ALLOW = "allow"


class People(PermissionCheck, Protocol):
    """The assembly's view of the organisation's people, for one tenant."""

    def person_exists(self, person_id: UUID) -> bool: ...

    def role_members(self, role: str) -> frozenset[UUID] | None:
        """The people holding a role, or None when there is no such role."""
        ...

    def role_holds(self, role: str, permission: str) -> bool:
        """Whether the role itself gives the right."""
        ...

    def holders(self, permission: str) -> frozenset[UUID]:
        """Everybody who holds a permission."""
        ...

    def line_above(self, person_id: UUID) -> tuple[UUID, ...]:
        """The person's managers, nearest first; the first is the line manager."""
        ...


@dataclass(frozen=True, slots=True)
class Who:
    kind: WhoKind
    #: A person id, a role name, or a declared chosen-person name. Empty for
    #: the two kinds of manager.
    ref: str = ""


@dataclass(frozen=True, slots=True)
class Step:
    kind: StepKind
    label: str
    who: tuple[Who, ...]
    how_many: int = 1
    due_in_days: int | None = None


@dataclass(frozen=True, slots=True)
class Path:
    when: tuple[Condition, ...]
    steps: tuple[Step, ...]
    #: The admin's explicit statement that this path needs no approval.
    no_approval_needed: bool = False


@dataclass(frozen=True, slots=True)
class Definition:
    """First matching path wins; `otherwise` always exists and may be empty."""

    otherwise: tuple[Step, ...]
    paths: tuple[Path, ...] = ()
    otherwise_no_approval: bool = False

    @property
    def routes(self) -> tuple[tuple[tuple[Step, ...], bool], ...]:
        """Each path's steps and whether it is marked "no approval needed"."""
        return (
            *((path.steps, path.no_approval_needed) for path in self.paths),
            (self.otherwise, self.otherwise_no_approval),
        )

    @property
    def conditions(self) -> tuple[Condition, ...]:
        return tuple(c for path in self.paths for c in path.when)


@dataclass(frozen=True, slots=True)
class ProcessSettings:
    """Approval is on for every process until an admin turns it off."""

    approval_required: bool = True
    #: A second person is never compulsory; switching this off requires one.
    allow_own_approval: bool = True
    #: One person may approve more than one step of the same item.
    allow_repeat_approver: bool = True
    #: Somebody with no authority limit may not approve.
    require_approver_limit: bool = False
    #: Takes a line-manager step when the person has no manager.
    fallback_approver: UUID | None = None
    #: Only for a process that declares an amount approved before.
    above_approved: AboveApproved = AboveApproved.APPROVE_AGAIN
    #: Only for such a process: what was approved before needs no second approval.
    skip_within_approved: bool = False


#: What an administrator is told about authority limits.
AUTHORITY_LIMIT_TEXT = (
    "How much a person or role may approve, per item or per period, in one "
    "currency. No limit set for a person or any role they hold: no limit applies "
    "to them, unless the process needs approver limits. A person limited only in "
    "another currency cannot approve. A person's own limit replaces their roles'; "
    "otherwise the highest of their roles' limits applies. A role's limit is for "
    "each member, not shared among them. Limits are not checked when approval is "
    "off. While a role that holds a limit does not exist, nobody it might bind "
    "can approve. A delegate's approval is checked and counted against the person "
    "they act for."
)

#: What an administrator is told about each setting: (label, meaning).
PROCESS_SETTING_TEXT: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        "approval_required": (
            "Approval required",
            "On: an item waits for its approval steps. Off: approval steps are "
            "skipped and nobody has to approve it.",
        ),
        "allow_own_approval": (
            "Allow own approval",
            "On: a person may approve their own item, giving a reason. Off: "
            "nobody can approve, reject or send back their own item (one they "
            "submitted or are named on); somebody else has to.",
        ),
        "allow_repeat_approver": (
            "Same person on several steps",
            "On: one person may approve more than one step of an item. Off: "
            "every approval must come from a different person.",
        ),
        "require_approver_limit": (
            "Approvers need a limit",
            "On: somebody with no authority limit for this process, their own or "
            "a role's, cannot approve. Off: they can approve any amount.",
        ),
        "fallback_approver": (
            "Approver when there is no manager",
            "Takes a line manager step for a person who has no manager. Empty: "
            "such an item is refused when it is submitted.",
        ),
        "skip_within_approved": (
            "No second approval within the approved amount",
            "On: an item within what was already approved for it needs no second "
            "approval. Off: it goes through its approval steps like any other. "
            "Each process has its own authority limits, so somebody held to a "
            "low limit here may have approved the larger amount beforehand.",
        ),
        "above_approved": (
            "Above the amount approved before",
            "'Approve again' sends the whole item through its approval steps; "
            "'refuse' does not accept it; 'allow' treats it like one within the "
            "amount, so it needs no second approval only when that setting is on.",
        ),
    }
)


@dataclass(frozen=True, slots=True)
class ProcessDeclaration:
    code: str
    subject_type: str
    facts: tuple[Fact, ...]
    #: Names such as claimant or creator. `submitter` is implicit.
    own_people: tuple[str, ...]
    commands: tuple[str, ...]
    #: An approver must also hold this.
    act_permission: str
    default_definition: Definition
    #: What applies until the organisation changes it. A module may suggest
    #: other defaults, but never approval off.
    default_settings: ProcessSettings = field(default_factory=ProcessSettings)
    #: Names such as approver: people a submission may name, for a step to use.
    chosen_people: tuple[str, ...] = ()
    #: The amount fact that authority limits are held against, if any.
    limited_fact: str | None = None
    #: The amount fact saying how much of the limited amount was approved
    #: before. Supplied only for an item that had such an approval.
    approved_before_fact: str | None = None
    #: What a list calls an item of this kind.
    title: str | None = None
    #: The kind of the record an item is about: it is opened on that record's
    #: page.
    kind: str = ""
    #: Where it is opened otherwise, on a page of the module's own: its path
    #: below the app's prefix, with `{subject_id}` in it.
    link: str | None = None
    #: A submission whose approver nobody can be is taken and waits, saying why,
    #: until somebody who manages runs chooses one. Otherwise it is refused.
    #: Nothing passes by itself either way.
    waits_when_nobody: bool = False
    #: The item is the asker's own money (a claim, an advance): a suspended
    #: asker still hears that it was answered, without details.
    own_money: bool = False
    #: The record kind for its number and who may read it, where ``kind`` is not
    #: said because the item is opened on a page of the module's own.
    record: str = ""

    def __post_init__(self) -> None:
        if self.approved_before_fact is not None:
            before = {f.code: f.kind for f in self.facts}.get(self.approved_before_fact)
            if before is not FactKind.AMOUNT or self.limited_fact is None:
                raise InvalidDefinition(
                    "approved_before_fact is a declared amount beside limited_fact"
                )
        if self.kind and self.link is not None:
            raise InvalidDefinition("an item opens on the kind's page or a link")
        if self.link is not None and not (
            self.link.startswith("/")
            and not self.link.startswith("//")
            # A browser reads a backslash as "/" and drops tabs and newlines.
            and self.link.isprintable()
            and "\\" not in self.link
            and "{subject_id}" in self.link
            and not {"{", "}"} & set(self.link.replace("{subject_id}", ""))
        ):
            raise InvalidDefinition("a link is a local path with {subject_id} in it")
        if self.limited_fact is not None:
            limited = {f.code: f.kind for f in self.facts}.get(self.limited_fact)
            if limited is not FactKind.AMOUNT:
                raise InvalidDefinition(
                    f"limited_fact {self.limited_fact!r} is not a declared amount"
                )
        if not self.default_settings.approval_required:
            raise InvalidDefinition("only an admin may turn approval off")
        for steps, no_approval in self.default_definition.routes:
            if no_approval or not any(s.kind is StepKind.APPROVAL for s in steps):
                raise InvalidDefinition(
                    "a declared default needs an approval step on every path; only "
                    "an admin may publish a path without one"
                )

    @property
    def fact_map(self) -> dict[str, Fact]:
        return {fact.code: fact for fact in self.facts}


@dataclass(frozen=True, slots=True)
class Published:
    version: int
    #: Advice for the publisher; publication succeeded.
    notes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SettingsSaved:
    settings: ProcessSettings
    #: Advice for the admin; the settings were saved.
    notes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class StepView:
    position: int
    kind: StepKind
    label: str
    state: StepState
    assignees: tuple[Who, ...]
    how_many: int
    due_on: date | None
    completed_by: UUID | None
    note: str | None


@dataclass(frozen=True, slots=True)
class Shown:
    """What a person was looking at when they decided.

    Take it from the waiting item or run that was put in front of them and send
    it back with their decision. A module passes it through; it never makes one.
    """

    run_id: UUID
    content_digest: str
    #: The step the person was asked to decide; 0 when none was open.
    position: int


#: What somebody is told when they decide on something that is no longer so.
CHANGED = "this changed, look again"


@dataclass(frozen=True, slots=True)
class RunView:
    id: UUID
    process_code: str
    subject_type: str
    subject_id: str
    content_digest: str
    command: str
    submitted_by: UUID
    state: RunState
    basis: Basis | None
    definition_version: int
    current_position: int | None
    outcome_reason: str | None
    acted_at: datetime | None
    steps: tuple[StepView, ...]

    @property
    def shown(self) -> Shown:
        return Shown(self.id, self.content_digest, self.current_position or 0)


@dataclass(frozen=True, slots=True)
class WaitingItem:
    run_id: UUID
    process_code: str
    subject_type: str
    subject_id: str
    content_digest: str
    position: int
    kind: StepKind
    label: str
    due_on: date | None
    overdue: bool
    #: Set when the person would act for somebody who delegated to them.
    on_behalf_of: UUID | None
    #: Acting would be approving their own item; a reason is required.
    own_item: bool
    #: What the item is called, where it opens, and how much it is for.
    title: str
    link: str | None
    amount: FactValue | None
    submitted_at: datetime
    age_days: int

    @property
    def shown(self) -> Shown:
        return Shown(self.run_id, self.content_digest, self.position)


@dataclass(frozen=True, slots=True)
class StepRecord:
    """An approval step of a run as a record's page lists it.

    ``note`` holds what a refusing approver wrote: a page that shows it to
    anybody new asks for that first."""

    id: UUID
    position: int
    kind: StepKind
    label: str
    state: StepState
    assignees: tuple[Who, ...]
    completed_by: UUID | None
    completed_at: datetime | None
    note: str | None
    #: When its run was started.
    sent_at: datetime


@dataclass(frozen=True, slots=True)
class SwitchedOff:
    """The organisation's choice that nobody approves a process."""

    id: UUID
    at: datetime
    by: UUID


@dataclass(frozen=True, slots=True)
class BlockedStep:
    """A current step with too few people able to act. Never skipped."""

    run_id: UUID
    position: int
    label: str
    needed: int
    available: int
    #: Why those assigned cannot act: an empty role, or a limit.
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class Clearance:
    run_id: UUID
    command: str
    subject_id: str
    content_digest: str
    basis: Basis
    definition_version: int
    #: The same key already acted. The owner must not perform the act again.
    already_acted: bool


# ── The stored document ─────────────────────────────────────────────────────


def _step_out(step: Step) -> dict[str, object]:
    return {
        "kind": str(step.kind),
        "label": step.label,
        "who": [{"kind": str(w.kind), "ref": w.ref} for w in step.who],
        "how_many": step.how_many,
        "due_in_days": step.due_in_days,
    }


def _step_in(document: Mapping[str, Any]) -> Step:
    return Step(
        kind=StepKind(document["kind"]),
        label=document["label"],
        who=tuple(Who(WhoKind(w["kind"]), w["ref"]) for w in document["who"]),
        how_many=document["how_many"],
        due_in_days=document["due_in_days"],
    )


def definition_document(definition: Definition) -> dict[str, object]:
    return {
        "paths": [
            {
                "when": [
                    {
                        "fact": c.fact,
                        "operator": str(c.operator),
                        "value": stored_value(c.value),
                    }
                    for c in path.when
                ],
                "steps": [_step_out(s) for s in path.steps],
                "no_approval_needed": path.no_approval_needed,
            }
            for path in definition.paths
        ],
        "otherwise": [_step_out(s) for s in definition.otherwise],
        "otherwise_no_approval": definition.otherwise_no_approval,
    }


def definition_from_document(
    document: Mapping[str, Any], declaration: ProcessDeclaration
) -> Definition:
    facts = declaration.fact_map

    def kind_of(code: str) -> FactKind | None:
        fact = facts.get(code)
        return fact.kind if fact else None

    def load(code: str, value: Any) -> Any:
        try:
            return loaded_value(kind_of(code), value)
        except Exception as error:  # the kernel's amount errors are not ValueError
            raise InvalidDefinition(
                f"the stored limit on {code!r} no longer fits the fact"
            ) from error

    return Definition(
        paths=tuple(
            Path(
                when=tuple(
                    Condition(
                        c["fact"],
                        Operator(c["operator"]),
                        load(c["fact"], c["value"]),
                    )
                    for c in path["when"]
                ),
                steps=tuple(_step_in(s) for s in path["steps"]),
                no_approval_needed=path["no_approval_needed"],
            )
            for path in document["paths"]
        ),
        otherwise=tuple(_step_in(s) for s in document["otherwise"]),
        otherwise_no_approval=document["otherwise_no_approval"],
    )
