"""What a rule may do to a ticket: the module's own commands, with the values
written in the rule. Never a status move and never anything that touches a
service or money."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from uuid import UUID

from dotmac_kernel.automation_port import (
    About,
    Effect,
    EffectField,
    RuleExample,
    offer_effect,
    offer_example,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import carry_out

from dotmac_ticketing import TicketActor, actions, service
from dotmac_ticketing.contracts import Priority, TeamQuery, TicketEdit
from dotmac_ticketing.models import TenantTicket
from dotmac_ticketing.ports import ticketing_ports


def _ticket(ctx: ListContext, about: About) -> tuple[TenantScope, int]:
    if about.kind != "ticket":
        raise BadRequestError("this is something a rule does to a ticket")
    scope = TenantScope(ctx.tenant_id)
    held = service.get_ticket(ctx.db, scope=scope, ticket_id=about.record_id, lock=True)
    if held is None:
        raise BadRequestError("the ticket is not there")
    return scope, held.version


def _edit(ctx: ListContext, about: About, edit: TicketEdit) -> None:
    scope, version = _ticket(ctx, about)
    # as a rule, so that a priority a person chose stays
    actions.edit_ticket(
        ctx.db,
        scope=scope,
        actor=TicketActor("rule", ref=str(about.rule_id)),
        holds=ctx.can,
        ticket_id=about.record_id,
        expected_version=version,
        edit=edit,
    )


def assign(ctx: ListContext, about: About, values: Mapping[str, str], key: str) -> str:
    scope, version = _ticket(ctx, about)
    actions.assign(
        ctx.db,
        scope=scope,
        actor=TicketActor.staff(ctx.actor.id),
        holds=ctx.can,
        ticket_id=about.record_id,
        expected_version=version,
        assignee_id=UUID(values["person"]),
    )
    return "Assigned."


def to_team(ctx: ListContext, about: About, values: Mapping[str, str], key: str) -> str:
    """The team is written in the rule by its name; an unknown name fails."""
    scope, version = _ticket(ctx, about)
    wanted = values["team"].strip().casefold()
    found = ticketing_ports().people.teams(ctx.db, scope, TeamQuery(limit=200))
    team = next((t for t in found if t.name.casefold() == wanted), None)
    if team is None:
        raise BadRequestError("there is no such team")
    held = service.get_ticket(ctx.db, scope=scope, ticket_id=about.record_id)
    assert held is not None
    actions.assign(
        ctx.db,
        scope=scope,
        actor=TicketActor("rule", ref=str(about.rule_id)),
        holds=ctx.can,
        ticket_id=about.record_id,
        expected_version=version,
        assignee_id=held.assigned_to_id,
        team_id=team.team_id,
    )
    return "Given to the team."


def priority(
    ctx: ListContext, about: About, values: Mapping[str, str], key: str
) -> str:
    try:
        wanted = Priority(values["priority"].strip().lower())
    except ValueError as exc:
        raise BadRequestError("that is not a priority") from exc
    _edit(
        ctx,
        about,
        TicketEdit(priority=wanted, replace_chosen=bool(values.get("also_chosen"))),
    )
    return "Priority set."


def category(
    ctx: ListContext, about: About, values: Mapping[str, str], key: str
) -> str:
    _edit(ctx, about, TicketEdit(category_code=values["category"].strip().lower()))
    return "Category set."


def close(ctx: ListContext, about: About, values: Mapping[str, str], key: str) -> str:
    """The ticket's own declared "Close ticket", with its right and its guards,
    as when a person presses it; the rule is named as the reason."""
    _ticket(ctx, about)
    carry_out(
        ctx,
        TenantTicket,
        "close",
        about.record_id,
        key=Key("form", key),
        reason=f"Rule: {about.rule_name}",
    )
    return "Closed."


def reply(ctx: ListContext, about: About, values: Mapping[str, str], key: str) -> str:
    scope, _ = _ticket(ctx, about)
    actions.reply(
        ctx.db,
        proof=None,
        scope=scope,
        actor=TicketActor.staff(ctx.actor.id),
        holds=ctx.can,
        ticket_id=about.record_id,
        body=values["text"],
        is_internal=False,
        key=key,
    )
    return "Replied."


_Run = Callable[[ListContext, About, Mapping[str, str], str], str]
_OFFERED: tuple[tuple[str, str, str, str, str, str, _Run], ...] = (
    (
        "ticketing.assign",
        "Assign the ticket",
        "ticketing.administer",
        "person",
        "Person",
        "person",
        assign,
    ),
    (
        "ticketing.team",
        "Give the ticket to a team",
        "ticketing.administer",
        "team",
        "Team",
        "text",
        to_team,
    ),
    (
        "ticketing.priority",
        "Set the ticket's priority",
        "ticketing.work",
        "priority",
        "Priority",
        "text",
        priority,
    ),
    (
        "ticketing.category",
        "Set the ticket's category",
        "ticketing.work",
        "category",
        "Category code",
        "text",
        category,
    ),
    (
        "ticketing.reply",
        "Reply on the ticket with a ready text",
        "ticketing.work",
        "text",
        "Text",
        "long",
        reply,
    ),
)


def offer() -> None:
    offer_example(
        RuleExample(
            "ticketing.unanswered",
            "No answer for a day: raise the priority",
            "ticket",
            "date",
            "ticketing.priority",
            event_value="unanswered_since",
            offset_days=1,
            conditions=(("closed_at", "empty", ""), ("resolved_at", "empty", "")),
            values=(("priority", "high"),),
        )
    )
    offer_effect(
        Effect("ticketing.close", "Close the ticket", "ticketing.work", (), close)
    )
    for code, label, right, name, said, how, run in _OFFERED:
        fields = [EffectField(name, said, how)]
        if code == "ticketing.priority":
            fields.append(
                EffectField(
                    "also_chosen", "Also when staff chose it", "tick", required=False
                )
            )
        offer_effect(Effect(code, label, right, tuple(fields), run))
