"""What an automation (a rule, a timer) may react to and may do on a ticket.

Only a declaration: no rule engine, no new dependency. Triggers are the events
the module already emits, with the payload fields a condition may test (and
their types); actions are the commands that already exist, with typed inputs
and the right the acting person or rule must hold. The test beside it checks
that every entry points at a real event or command, and that every field is
really in the payload. What Sub's ticket automation has and this does not is in
``NOT_YET``.

Rules and timers act as ``TicketActor.rule`` or ``TicketActor.system``: the
application vouches for them, so ``right`` is what a PERSON authoring the rule
must hold, not something the command asks of the rule at run time.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

from dotmac_ticketing.lifecycle import Priority, Status

ValueType = Literal["string", "enum", "uuid", "int", "bool", "list"]
ACTOR_KINDS: Final = ("staff", "customer", "employee", "system", "rule", "import")
_STATUSES: Final = tuple(s.value for s in Status)


@dataclass(frozen=True, slots=True)
class ConditionField:
    key: str
    value_type: ValueType
    enum_values: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Trigger:
    #: The event type, as in the manifest's ``outbox_event_types``.
    event: str
    fields: tuple[ConditionField, ...]


@dataclass(frozen=True, slots=True)
class ActionInput:
    key: str
    value_type: ValueType
    #: Where it goes: a parameter of the command, or ``edit.<field>`` of a
    #: ``TicketEdit``.
    target: str
    required: bool = True
    enum_values: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Action:
    key: str
    #: ``module.function`` inside ``dotmac_ticketing``.
    command: str
    inputs: tuple[ActionInput, ...]
    #: The permission an author of the rule must hold (None: any ticket work).
    right: str | None
    #: Parameters the engine supplies itself (the retry key, the actor...).
    supplied: tuple[str, ...] = (
        "scope",
        "actor",
        "holds",
        "ticket_id",
        "expected_version",
        "ports",
    )


_ACTOR = ConditionField("actor_kind", "enum", ACTOR_KINDS)
_QUIET = ConditionField("quiet", "bool")
_VERSION = ConditionField("version", "int")
_PRIORITIES = tuple(p.value for p in Priority)

TRIGGERS: Final[tuple[Trigger, ...]] = (
    Trigger(
        "ticketing.ticket.created",
        (
            ConditionField("status", "enum", _STATUSES),
            ConditionField("priority", "enum", _PRIORITIES),
            _VERSION,
            _ACTOR,
            _QUIET,
        ),
    ),
    Trigger(
        "ticketing.ticket.changed",
        (ConditionField("fields", "list"), _VERSION, _ACTOR, _QUIET),
    ),
    Trigger(
        "ticketing.ticket.status_changed",
        (
            ConditionField("from", "enum", _STATUSES),
            ConditionField("to", "enum", _STATUSES),
            ConditionField("reason_code", "string"),
            _VERSION,
            _ACTOR,
            _QUIET,
        ),
    ),
    Trigger(
        "ticketing.ticket.assigned",
        (
            ConditionField("assignee_id", "uuid"),
            ConditionField("team_id", "uuid"),
            _VERSION,
            _ACTOR,
            _QUIET,
        ),
    ),
    Trigger(
        "ticketing.ticket.merged",
        (ConditionField("into_id", "uuid"), _VERSION, _ACTOR, _QUIET),
    ),
    Trigger(
        "ticketing.comment.added",
        (
            ConditionField("is_internal", "bool"),
            ConditionField("author_kind", "enum", ACTOR_KINDS),
            _ACTOR,
            _QUIET,
        ),
    ),
    Trigger(
        "ticketing.ticket.confirmation_asked",
        (
            ConditionField("state", "string"),
            ConditionField("via", "string"),
            _VERSION,
            _ACTOR,
        ),
    ),
    Trigger(
        "ticketing.ticket.confirmation_settled",
        (
            ConditionField("state", "string"),
            ConditionField("via", "string"),
            _VERSION,
            _ACTOR,
        ),
    ),
)

ACTIONS: Final[tuple[Action, ...]] = (
    Action(
        "ticket.assign",
        "actions.assign",
        (
            ActionInput("assignee_id", "uuid", "assignee_id", required=False),
            ActionInput("team_id", "uuid", "team_id", required=False),
        ),
        "ticketing.administer",
    ),
    Action(
        "ticket.set_priority",
        "actions.edit_ticket",
        (ActionInput("priority", "enum", "edit.priority", enum_values=_PRIORITIES),),
        "ticketing.work",
    ),
    Action(
        "ticket.set_category",
        "actions.edit_ticket",
        (ActionInput("category_code", "string", "edit.category_code"),),
        "ticketing.work",
    ),
    Action(
        "ticket.move",
        "actions.move_ticket",
        (
            ActionInput(
                "target",
                "enum",
                "target",
                enum_values=tuple(s for s in _STATUSES if s != Status.MERGED.value),
            ),
            ActionInput("reason", "string", "reason", required=False),
        ),
        # Cancelling needs the administer right; the engine checks the target.
        "ticketing.work",
    ),
    Action(
        "ticket.reply",
        "actions.reply",
        (
            ActionInput("body", "string", "body"),
            ActionInput("is_internal", "bool", "is_internal"),
        ),
        "ticketing.work",
        supplied=("scope", "actor", "holds", "ticket_id", "ports", "key", "proof"),
    ),
    Action(
        "ticket.add_person",
        "people.add_person",
        (
            ActionInput("role", "string", "role"),
            ActionInput("person_id", "uuid", "person_id"),
        ),
        "ticketing.work",
    ),
    Action(
        "ticket.relate",
        "relations.relate",
        (
            ActionInput("other_id", "uuid", "other_id"),
            ActionInput("kind", "enum", "kind", enum_values=("related", "duplicate")),
            ActionInput("reason", "string", "reason", required=False),
        ),
        "ticketing.work",
        supplied=("scope", "actor", "holds", "ticket_id", "expected_version", "ports"),
    ),
)

#: What Sub's ticket automation (``automation_capabilities``, the support
#: operations domain in ``sot_registry`` and ``automation_actions``) has and this
#: declaration does not, with the reason. Nothing here is built; each line names
#: where it would come from.
NOT_YET: Final[tuple[tuple[str, str], ...]] = (
    (
        "trigger support.ticket.priority_changed",
        "readable today from `changed` with `fields` containing priority; no event of its own",
    ),
    (
        "trigger support.ticket.sla_breached",
        "belongs to the clock module (response and resolution clocks), not the ticket core",
    ),
    ("trigger support.ticket.scheduled", "belongs to the clock or scheduler module"),
    (
        "triggers resolution_requested, resolution_confirmed, resolution_disputed",
        "covered by confirmation_asked and confirmation_settled with `state`; a rule on the old names needs the mapping",
    ),
    (
        "condition customer_id (Sub)",
        "the events carry no link or customer id; add link ids to the created payload, or let the rule engine read links by ticket id",
    ),
    (
        "condition ticket_type (Sub)",
        "the events carry no category code; add `category` to the created and changed payloads",
    ),
    (
        "condition channel (Sub)",
        "the events carry no channel; add it to the created payload",
    ),
    (
        "condition service_team_id (Sub), team on created",
        "only `assigned` carries the team; add team_id to the created payload",
    ),
    (
        "condition on a free-text area (Sub)",
        "not offered: location comes from the address",
    ),
    (
        "Sub statuses lastmile_rerun, site_under_construction, pending_confirmation",
        "not statuses here: waiting reasons are data and confirmation is its own state",
    ),
    (
        "action support.ticket.assign_service_team",
        "present as ticket.assign with team_id (a rule actor assigns as a rule)",
    ),
    (
        "action support.ticket.set_priority",
        "present as ticket.set_priority; a rule never clears a priority a person chose (priority_source)",
    ),
    (
        "actions pause or suspend the linked customer's service",
        "belong to the service module, not ticketing",
    ),
    (
        "actions that set project, work-order, lead or quote status",
        "belong to those modules",
    ),
    (
        "retry key per action (event, rule version, step)",
        "the engine passes it as `key` to reply; the other commands are idempotent by version and by doing nothing when nothing changes",
    ),
)
