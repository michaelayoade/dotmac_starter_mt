"""Workforce commands and the typed contracts of the assignment rules."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID

from dotmac_workforce.conditions import Fact


class WorkforceError(Exception):
    """Base workforce refusal."""


class Conflict(WorkforceError):
    """The requested workforce mutation is inadmissible."""


class StaleVersion(Conflict):
    """The row changed since the caller read it (`expected_version` differs)."""


class InvalidRule(WorkforceError):
    """A rule, its settings or a request is not acceptable as given.

    Condition refusals carry a `code` (see `dotmac_workforce.conditions`) and
    the condition's `index` from 0 (None for the whole list)."""

    def __init__(
        self, message: str = "", *, code: str = "invalid", index: int | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.index = index


class UnknownFact(InvalidRule):
    """A fact the application never declared for the subject kind."""


class UnknownSubject(InvalidRule):
    """A subject kind the application never declared."""


@dataclass(frozen=True, slots=True)
class CreateTeam:
    code: str
    name: str


@dataclass(frozen=True, slots=True)
class CreateSkill:
    code: str
    name: str


@dataclass(frozen=True, slots=True)
class AddTeamMember:
    team_id: UUID
    worker_reference: str
    joined_at: datetime


@dataclass(frozen=True, slots=True)
class CertifyWorkerSkill:
    worker_reference: str
    skill_id: UUID
    proficiency: int
    verified_at: datetime


@dataclass(frozen=True, slots=True)
class CreateShift:
    team_id: UUID
    starts_at: datetime
    ends_at: datetime
    capacity: int


@dataclass(frozen=True, slots=True)
class RecordAvailability:
    worker_reference: str
    starts_at: datetime
    ends_at: datetime
    available: bool
    source_reference: str


@dataclass(frozen=True, slots=True)
class DispatchWork:
    work_reference: str
    team_id: UUID
    worker_reference: str
    required_skill_id: UUID
    scheduled_for: datetime
    decided_at: datetime
    shift_id: UUID | None = None


# ---------------------------------------------------------------------------
# Assignment rules (wf_0002). One engine for every declared subject kind;
# subjects, facts, roles and values are data the application declares.
# ---------------------------------------------------------------------------

#: Strategies a rule can use.
TEAM_ONLY = "team_only"
DIRECT = "direct"
ROUND_ROBIN = "round_robin"
LEAST_LOADED = "least_loaded"
STRATEGIES = (TEAM_ONLY, DIRECT, ROUND_ROBIN, LEAST_LOADED)
#: How many matching rules a subject kind applies.
APPLY_FIRST = "first"
APPLY_ALL = "all"
APPLY_MODES = (APPLY_FIRST, APPLY_ALL)

#: Outcomes of a decision (`RulesOutcome.outcome`).
OUTCOME_ASSIGNED = "assigned"  # at least one person to add
OUTCOME_TEAM_ONLY = "team_only"  # a team and no person
OUTCOME_UNCHANGED = "unchanged"  # matched, but nothing is left to change
OUTCOME_NO_CANDIDATES = "no_candidates"  # matched, nobody could be chosen
OUTCOME_NO_RULE = "no_rule"  # nothing matched
OUTCOME_DISABLED = "disabled"  # the subject kind has rules switched off
OUTCOMES = (
    OUTCOME_ASSIGNED,
    OUTCOME_TEAM_ONLY,
    OUTCOME_UNCHANGED,
    OUTCOME_NO_CANDIDATES,
    OUTCOME_NO_RULE,
    OUTCOME_DISABLED,
)

#: Put in `RuleRequest.chosen_by_person` when a person chose the subject's team:
#: no rule then sets or changes the team. Role names in the same set protect
#: those roles.
CHOSEN_TEAM = "@team"

#: A fact value as an application hands it over: one text, a list of texts (tags,
#: place and category paths), or none. A fact with no value never matches a
#: condition other than "is empty"; a value of the wrong kind judges `invalid`
#: and never stops anything from being saved.
FactValue = object

#: One stored condition: ``{"field_key", "operator", "value"}``.
Condition = Mapping[str, object]


@dataclass(frozen=True, slots=True)
class PersonRole:
    """A person holding a role on a subject. Roles are the application's words."""

    role: str
    person_id: UUID


@dataclass(frozen=True, slots=True)
class SubjectKind:
    """A kind of thing the rules can assign, declared once by the application.

    `facts` (typed `Fact` declarations) are the only names a condition or a
    request may use. `single_roles`
    are roles one person holds at a time (a rule fills them only when empty);
    every other role takes any number of people. `uncleared_roles` are never
    emptied by a rule.
    """

    code: str
    facts: tuple[Fact, ...] = ()
    single_roles: frozenset[str] = frozenset()
    #: Roles a clearing rule never empties, because the application keeps them
    #: below the subject (for example work assigned item by item).
    uncleared_roles: frozenset[str] = frozenset()
    #: Every role the subject kind has. `chosen_by_person` may name only these
    #: (and `CHOSEN_TEAM`); anything else is refused as a typing mistake.
    roles: frozenset[str] = frozenset()
    #: False: such work holds no team, so a rule can't give it to one.
    takes_team: bool = True
    #: What trying a rule out does not look at, for the person trying.
    not_tried: str = ""


@dataclass(frozen=True, slots=True)
class RulePerson:
    role: str
    person_id: UUID
    position: int = 0


@dataclass(frozen=True, slots=True)
class RuleView:
    """A saved rule as the engine and the screens read it."""

    id: UUID
    name: str
    subject_types: tuple[str, ...]
    priority: int
    conditions: tuple[Condition, ...]
    team_id: UUID | None
    strategy: str
    everyone_on_team: bool
    clear_earlier: bool
    max_open: int | None
    active: bool
    version: int
    pick_role: str | None
    people: tuple[RulePerson, ...]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class SaveRule:
    """Create (`rule_id` None, needs a retry key) or replace a rule.

    `conditions` is the list of conditions, all of which must match (empty =
    every request); they are checked and stored as in `dotmac_workforce.conditions`.
    `known_values` (optional, per fact) are the codes the application confirms
    for this save (places, categories, teams). `people` replace the
    rule's people. `pick_role` is the role a person chosen from the team takes;
    it is required
    for round robin, least loaded and everyone-on-team rules and has no default.
    """

    name: str
    strategy: str
    at: datetime
    subject_types: tuple[str, ...] = ()
    priority: int = 0
    conditions: Sequence[Condition] = ()
    known_values: Mapping[str, Sequence[str]] = field(default_factory=dict)
    team_id: UUID | None = None
    everyone_on_team: bool = False
    clear_earlier: bool = False
    max_open: int | None = None
    active: bool = True
    people: tuple[RulePerson, ...] = ()
    pick_role: str | None = None
    rule_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class AssignmentSettingsView:
    subject_type: str
    enabled: bool
    apply: str
    max_open: int | None
    rerun_facts: tuple[str, ...]
    version: int  # 0 = nothing saved yet, these are the defaults


@dataclass(frozen=True, slots=True)
class SaveAssignmentSettings:
    subject_type: str
    at: datetime
    enabled: bool = False
    apply: str = APPLY_FIRST
    max_open: int | None = None
    rerun_facts: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RuleRequest:
    """What is asked of the rules. `facts` are the declared facts of the subject;
    `chosen_by_person` are the roles a person set by hand (never touched)."""

    subject_type: str
    subject_reference: str
    facts: Mapping[str, FactValue]
    current_team_id: UUID | None
    current_people: tuple[PersonRole, ...]
    chosen_by_person: frozenset[str]
    at: datetime
    actor_reference: str | None = None


@dataclass(frozen=True, slots=True)
class Candidate:
    person_id: UUID
    available: bool = True
    weight: int = 1


@dataclass(frozen=True, slots=True)
class CandidateTrace:
    person_id: UUID
    available: bool
    weight: int
    open_count: int | None
    excluded: str | None  # unavailable, weight_zero, over_limit
    picked: bool


@dataclass(frozen=True, slots=True)
class RuleTrace:
    """Why one rule did or did not act. `why` is a code, not prose."""

    rule_id: UUID
    rule_name: str
    matched: bool
    why: str  # matched, subject_type, condition:<field_key>:<result>, role_held, ...
    result: str | None  # outcome this rule would give, if it matched
    candidates: tuple[CandidateTrace, ...] = ()
    #: Team members that cannot be chosen, with the reason, e.g.
    #: ``unusable_member:<reference>:not_a_person_id``.
    notes: tuple[str, ...] = ()
    #: `{"field_key", "operator", "result"}` for every condition, in rule order
    #: (none is skipped). Empty when the rule was refused on subject kind.
    conditions: tuple[Mapping[str, object], ...] = ()


@dataclass(frozen=True, slots=True)
class RulesOutcome:
    outcome: str
    team_id: UUID | None  # a team to set, None = leave the team alone
    people: tuple[PersonRole, ...]  # people to add
    clear_roles: tuple[str, ...]  # roles to empty first (never a person's own)
    rule_id: UUID | None
    trace: tuple[RuleTrace, ...]
    #: The decision row that ``propose`` recorded; None when nothing was recorded.
    decision_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class DecisionView:
    id: UUID
    subject_type: str
    subject_reference: str
    outcome: str
    rule_id: UUID | None
    rule_version: int | None
    team_id: UUID | None
    people: tuple[PersonRole, ...]
    candidates: tuple[Mapping[str, object], ...]
    trace: tuple[Mapping[str, object], ...]
    facts: Mapping[str, object]  # exactly as sent, same order
    at: datetime
    actor_reference: str | None
    #: A copy of every rule that acted, as it was then: id, name, version,
    #: subject_types, priority, conditions, strategy, team_id, pick_role,
    #: everyone_on_team, clear_earlier, max_open, people.
    rules: tuple[Mapping[str, object], ...] = ()
    #: What really happened to each person after the decision was applied, in
    #: the order it was recorded (the decision itself never changes).
    results: tuple[OutcomeView, ...] = ()


#: What the application records after it applied a decision, one fixed code per
#: person or per team: no free text.
PERSON_OUTCOME_CODES = (
    "assigned",
    "skipped_not_assignable",
    "skipped_left",
    "kept_chosen",
    "not_applied",
)
#: The codes about a team: it was refused, or a person's choice of team stood.
TEAM_OUTCOME_CODES = ("team_refused", "team_kept_chosen")
OUTCOME_CODES = (*PERSON_OUTCOME_CODES, *TEAM_OUTCOME_CODES)


@dataclass(frozen=True, slots=True)
class RecordOutcome:
    """One line about a person (``person_id`` and a person code) or about a team
    (``team_id`` and a team code), never both."""

    decision_id: UUID
    person_id: UUID | None
    code: str  # one of OUTCOME_CODES
    at: datetime
    team_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class OutcomeView:
    person_id: UUID | None
    code: str
    at: datetime
    team_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class SaveTeam:
    code: str
    name: str
    description: str | None = None
    lead_reference: str | None = None
    auto_assign: bool = True
    active: bool = True
    team_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class TeamView:
    id: UUID
    code: str
    name: str
    description: str | None
    lead_reference: str | None
    auto_assign: bool
    active: bool
    version: int


@dataclass(frozen=True, slots=True)
class MemberView:
    team_id: UUID
    worker_reference: str
    role: str | None
    available: bool
    weight: int
    joined_at: datetime
    left_at: datetime | None


@dataclass(frozen=True, slots=True)
class ChangeMember:
    """Add a person to a team or change their role, availability or weight."""

    team_id: UUID
    worker_reference: str
    at: datetime
    role: str | None = None
    available: bool = True
    weight: int = 1


@dataclass(frozen=True, slots=True)
class RemoveMember:
    team_id: UUID
    worker_reference: str
    at: datetime


@dataclass(frozen=True, slots=True)
class ImportRule:
    """A rule as the move tool brings it: ids and dates kept, nothing judged."""

    rule: SaveRule
    rule_id: UUID
    created_at: datetime
    version: int = 1


@dataclass(frozen=True, slots=True)
class ImportTurn:
    rule_id: UUID
    last_person_id: UUID | None
    given: int = 0


@dataclass(frozen=True, slots=True)
class ImportMember:
    team_id: UUID
    worker_reference: str
    joined_at: datetime
    role: str | None = None
    available: bool = True
    weight: int = 1
    left_at: datetime | None = None


ApplyMode = Literal["first", "all"]

__all__ = [
    "APPLY_ALL",
    "APPLY_FIRST",
    "APPLY_MODES",
    "CHOSEN_TEAM",
    "DIRECT",
    "LEAST_LOADED",
    "OUTCOMES",
    "OUTCOME_ASSIGNED",
    "OUTCOME_CODES",
    "PERSON_OUTCOME_CODES",
    "TEAM_OUTCOME_CODES",
    "OUTCOME_DISABLED",
    "OUTCOME_NO_CANDIDATES",
    "OUTCOME_NO_RULE",
    "OUTCOME_TEAM_ONLY",
    "OUTCOME_UNCHANGED",
    "ROUND_ROBIN",
    "STRATEGIES",
    "TEAM_ONLY",
    "AddTeamMember",
    "ApplyMode",
    "AssignmentSettingsView",
    "Candidate",
    "CandidateTrace",
    "CertifyWorkerSkill",
    "ChangeMember",
    "Condition",
    "Conflict",
    "CreateShift",
    "CreateSkill",
    "CreateTeam",
    "DecisionView",
    "DispatchWork",
    "Fact",
    "FactValue",
    "ImportMember",
    "ImportRule",
    "ImportTurn",
    "InvalidRule",
    "MemberView",
    "OutcomeView",
    "PersonRole",
    "RecordAvailability",
    "RecordOutcome",
    "RemoveMember",
    "RulePerson",
    "RuleRequest",
    "RuleTrace",
    "RuleView",
    "RulesOutcome",
    "SaveAssignmentSettings",
    "SaveRule",
    "SaveTeam",
    "StaleVersion",
    "SubjectKind",
    "TeamView",
    "UnknownFact",
    "UnknownSubject",
    "WorkforceError",
]
