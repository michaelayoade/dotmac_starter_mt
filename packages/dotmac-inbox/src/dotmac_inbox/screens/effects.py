"""What a rule may do to a conversation: hand it to somebody or a team, and tag
it, by inbox's own commands."""

from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from dotmac_kernel.automation_port import About, Effect, EffectField, offer_effect
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.lists import ListContext

from dotmac_inbox.screens import commands


def _conversation(about: About) -> UUID:
    if about.kind != "conversation":
        raise BadRequestError("this is something a rule does to a conversation")
    return about.record_id


def _team(ctx: ListContext, name: str) -> str:
    wanted = name.strip().lower()
    for queue, label in commands.queues(ctx):
        if label.strip().lower() == wanted:
            return queue
    raise BadRequestError("there is no team of that name")


def to_team(ctx: ListContext, about: About, values: Mapping[str, str], key: str) -> str:
    record = _conversation(about)
    commands.to_team(ctx, record, {"queue": _team(ctx, values["team"])})
    return "Given to the team."


def assign(ctx: ListContext, about: About, values: Mapping[str, str], key: str) -> str:
    record = _conversation(about)
    commands.assign(
        ctx,
        record,
        {"queue": _team(ctx, values["team"]), "person": values["person"]},
    )
    return "Assigned."


def tag(ctx: ListContext, about: About, values: Mapping[str, str], key: str) -> str:
    row = commands.working(ctx, _conversation(about))
    held = list(row.tags or ())
    word = values["tag"].strip()
    if word:  # already there counts too: it is said again now
        row.tags = held if word in held else [*held, word]
        row.labelled_at = ctx.now
    return "Tagged."


def offer() -> None:
    team = EffectField("team", "Team")
    for code, label, fields, run in (
        ("inbox.to_team", "Give the conversation to a team", (team,), to_team),
        (
            "inbox.assign",
            "Assign the conversation",
            (team, EffectField("person", "Person", "person")),
            assign,
        ),
        ("inbox.tag", "Tag the conversation", (EffectField("tag", "Tag"),), tag),
    ):
        offer_effect(Effect(code, label, "inbox.work", fields, run))
