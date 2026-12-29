"""Posts as records with pages: what is said, the text for each channel, the
pictures on the post's page, and the day it is planned for.

A post is written and made ready here. Nothing is sent or published from this
module."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import channels
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    action,
    choice,
    day,
    existing,
    kept,
    kind,
    lets_go,
    link,
    moment,
    none,
    reference,
    removed_only,
    steps,
    text,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    FilterSpec,
    ListContext,
)
from dotmac_kernel.models import Party
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select

from dotmac_content.approval import ASK_REFUSALS
from dotmac_content.lifecycle import (
    ContentItemState,
    ContentPlanStatus,
    validate_plan_date_range,
)
from dotmac_content.models import ContentItem, ContentPlan, ContentVariant

__all__ = [
    "CHANGE",
    "PLAN",
    "PLAN_CHANGE",
    "PLAN_READ",
    "POST",
    "POST_TEXT",
    "READ",
    "writers",
]

READ: Final = "content.post.read"
CHANGE: Final = "content.post.change"
# a list's code is its read right's, so plans need rights of their own
PLAN_READ: Final = "content.content_plan.read"
PLAN_CHANGE: Final = "content.content_plan.change"

_NOT_THERE: Final = T("content.gone", "This record was not found")
NOT_THERE: Final = _NOT_THERE
_NOT_DRAFT: Final = T("content.not_draft", "Put the post back to draft first")
_NO_CHANNEL: Final = T("content.no_channel", "Choose a channel from the list")
_HAS_ONE: Final = T("content.has_text", "This post has a text for that channel")

_SEEN = Use.LIST | Use.PAGE | Use.FILE | Use.API
_GIVEN = _SEEN | Use.CREATE | Use.CHANGE


def _step(code: str, label: str, start: tuple[str, ...], to: str, **more: Any) -> Any:
    return action(code, label, right=CHANGE, from_states=start, to=to, **more)


existing(
    ContentItem,
    kind(
        "post",
        "Post",
        read=READ,
        change=CHANGE,
        sees=EVERYONE_WITH_THE_RIGHT,
        title="title",
        files=("draft",),
        ends=kept("what was published and approved is kept: a post is archived"),
        lifecycle=steps(
            "state",
            start="draft",
            actions=(
                _step(
                    "ask_approval",
                    "Ask approval",
                    ("draft",),
                    "",
                    undone_by=(
                        "can't be undone, because the request stands with "
                        "Approvals, which answers it"
                    ),
                ),
                _step(
                    "ready",
                    "Ready",
                    ("draft",),
                    "ready",
                    undone_by="back_to_draft",
                ),
                lets_go(
                    _step(
                        "back_to_draft",
                        "Back to draft",
                        ("ready",),
                        "draft",
                        no_reason="It only opens the post for changes again.",
                        undone_by="ready",
                    )
                ),
                _step(
                    "plan",
                    "Plan",
                    ("draft", "ready"),
                    "",
                    sets=("planned_for",),
                    undone_by=(
                        "can't be undone, because another day is planned over "
                        "it the same way"
                    ),
                ),
                lets_go(
                    _step(
                        "archive",
                        "Archive",
                        ("draft", "ready"),
                        "archived",
                        undone_by="can't be undone, because an archived post is final",
                    )
                ),
            ),
        ),
    ),
    forms=True,
    title=text("Title", 300, uses=_GIVEN | Use.SEARCH),
    body=text("Text", uses=Use.PAGE | Use.API | Use.CREATE | Use.CHANGE),
    state=choice("Status", ContentItemState, uses=_SEEN | Use.FILTER),
    planned_for=moment("Planned for", uses=_SEEN | Use.FILTER | Use.SORT | Use.CREATE),
    campaign_id=reference(
        "Campaign",
        why="a campaign, where that module is on",
        of="campaigns.marketing_campaign",
        kept="campaign_name",
        uses=Use.LIST | Use.CREATE | Use.CHANGE | Use.FILTER,
    ),
    campaign_name=text("Campaign name", 200, uses=Use.LIST),
    created_by_ref=reference(
        "Written by",
        why="the staff member who wrote it",
        uses=Use.LIST | Use.PAGE | Use.FILTER,
    ),
)

existing(
    ContentVariant,
    kind(
        "post_text",
        "Channel text",
        read=READ,
        change=CHANGE,
        lifecycle=none("belongs to its post"),
        sees=THROUGH_PARENT,
        parent="content_item_id",
        title="variant_key",
        ends=removed_only("when a person removes the channel's own text"),
        never_from_file="Written on its content item. Nobody has a file of these.",
    ),
    forms=True,
    content_item_id=link("post", "Post", uses=_SEEN | Use.CREATE | Use.FILTER),
    variant_key=text("Channel", 120, uses=_SEEN),
    title_override=text("Title", 300, uses=_GIVEN),
    body_override=text("Text", uses=_GIVEN),
)


def _make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    ctx.db.add(
        ContentItem(
            id=record_id,
            tenant_id=ctx.tenant_id,
            created_by_ref=ctx.actor.id,
            title=str(values.get("title") or "").strip(),
            body=str(values.get("body") or "").strip(),
            planned_for=values.get("planned_for"),
            campaign_id=values.get("campaign_id"),
            campaign_name=values.get("campaign_name"),
        )
    )
    return record_id


def _draft(ctx: ListContext, post_id: UUID) -> None:
    """The texts change only while their post is a draft."""
    post = ctx.db.get(ContentItem, post_id)
    if post is None or post.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_THERE)
    if post.state != ContentItemState.DRAFT:
        raise ActionRefused(_NOT_DRAFT)


def _channels(ctx: ListContext) -> list[tuple[str, str]]:
    return sorted(
        ((one.code, one.name) for one in channels.declared().values()),
        key=lambda pair: pair[1].lower(),
    )


def _make_text(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    post_id = values["content_item_id"]
    _draft(ctx, post_id)
    code = str(values.get("channel") or "")
    if code not in channels.declared():
        raise ActionRefused(_NO_CHANNEL)
    if ctx.db.scalar(
        select(ContentVariant.id).where(
            ContentVariant.tenant_id == ctx.tenant_id,
            ContentVariant.content_item_id == post_id,
            ContentVariant.variant_key == code,
        )
    ):
        raise ActionRefused(_HAS_ONE)
    ctx.db.add(
        ContentVariant(
            id=record_id,
            tenant_id=ctx.tenant_id,
            content_item_id=post_id,
            variant_key=code,
            title_override=values.get("title_override") or None,
            body_override=values.get("body_override") or None,
        )
    )
    return record_id


def _own_text(ctx: ListContext, record_id: UUID) -> ContentVariant:
    row = ctx.db.get(ContentVariant, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_THERE)
    _draft(ctx, row.content_item_id)
    return row


def _change_text(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _own_text(ctx, record_id)
    if "title_override" in values:
        row.title_override = values["title_override"] or None
    if "body_override" in values:
        row.body_override = values["body_override"] or None


def _remove_text(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    ctx.db.delete(_own_text(ctx, record_id))


def writers(db: Any, tenant_id: UUID) -> Sequence[tuple[Any, str, str]]:
    """Who has a row in the calendar: whoever wrote a post."""
    rows = db.execute(
        select(Party.id, Party.display_name)
        .where(
            Party.tenant_id == tenant_id,
            Party.id.in_(
                select(ContentItem.created_by_ref).where(
                    ContentItem.tenant_id == tenant_id
                )
            ),
        )
        .order_by(Party.display_name)
    ).all()
    return [(row[0], row[1], "") for row in rows]


POST: Final = resource(
    ContentItem,
    create=_make,
    refusals=ASK_REFUSALS,
    filter_words=(
        FilterSpec(
            "campaign_id",
            T("content.filter.campaign", "Campaign"),
            common=False,
            record="marketing_campaign",
        ),
    ),
)

POST_TEXT: Final = resource(
    ContentVariant,
    create=_make_text,
    change=_change_text,
    ask=(
        ActionField(
            "channel",
            T("content.channel", "Channel"),
            "select",
            required=True,
            options=_channels,
        ),
    ),
    refusals=(_NOT_THERE, _NOT_DRAFT, _NO_CHANNEL, _HAS_ONE),
    filter_words=(
        FilterSpec(
            "content_item_id",
            T("content.filter.post", "Post"),
            common=False,
            record="post",
        ),
    ),
    actions=(
        record_action(
            "remove",
            T("content.text.remove", "Remove"),
            CHANGE,
            _remove_text,
            refusals=(_NOT_THERE, _NOT_DRAFT),
            confirm=T("content.text.remove.effect", "Remove this text?"),
        ),
    ),
)


def _plan_step(
    code: str, label: str, start: tuple[str, ...], to: str, **more: Any
) -> Any:
    return action(code, label, right=PLAN_CHANGE, from_states=start, to=to, **more)


existing(
    ContentPlan,
    kind(
        "content_plan",
        "Content plan",
        read=PLAN_READ,
        change=PLAN_CHANGE,
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends=kept("its posts stay readable under it: a plan is archived"),
        lifecycle=steps(
            "status",
            start="draft",
            running=("active", "paused"),
            open={"*": ("active", "paused")},
            actions=(
                action(
                    "activate",
                    "Start",
                    right=PLAN_CHANGE,
                    from_states=("draft",),
                    to="active",
                    undone_by="pause",
                ),
                lets_go(
                    _plan_step(
                        "pause",
                        "Put on hold",
                        ("active",),
                        "paused",
                        undone_by="resume",
                    )
                ),
                _plan_step(
                    "resume",
                    "Resume",
                    ("paused",),
                    "active",
                    undone_by="pause",
                ),
                action(
                    "complete",
                    "Finish",
                    right=PLAN_CHANGE,
                    from_states=("active", "paused"),
                    to="completed",
                    undone_by="can't be undone, because a finished plan is not rerun",
                ),
                lets_go(
                    action(
                        "archive",
                        "Archive",
                        right=PLAN_CHANGE,
                        from_states=("draft", "active", "paused", "completed"),
                        to="archived",
                        undone_by="can't be undone, because an archived plan is final",
                    )
                ),
            ),
        ),
    ),
    forms=True,
    name=text("Name", 200, uses=_GIVEN | Use.SEARCH),
    description=text("Description", uses=Use.PAGE | Use.CREATE | Use.CHANGE),
    starts_on=day("Start", uses=_GIVEN | Use.FILTER),
    ends_on=day("End", uses=_GIVEN | Use.FILTER),
    status=choice("Status", ContentPlanStatus, uses=_SEEN | Use.FILTER),
    created_by_ref=reference(
        "Made by", why="the staff member who made it", uses=Use.LIST | Use.PAGE
    ),
)

_DATES: Final = T("content.plan.dates", "The end is before the start")


def _in_order(starts_on: Any, ends_on: Any) -> None:
    try:
        validate_plan_date_range(starts_on, ends_on)
    except ValueError:
        raise ActionRefused(_DATES) from None


def _make_plan(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    _in_order(values.get("starts_on"), values.get("ends_on"))
    ctx.db.add(
        ContentPlan(
            id=record_id,
            tenant_id=ctx.tenant_id,
            created_by_ref=ctx.actor.id,
            name=str(values.get("name") or "").strip(),
            description=values.get("description") or None,
            starts_on=values.get("starts_on"),
            ends_on=values.get("ends_on"),
        )
    )
    return record_id


def _change_plan(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(ContentPlan, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_THERE)
    _in_order(
        values.get("starts_on", row.starts_on), values.get("ends_on", row.ends_on)
    )
    if "name" in values:
        row.name = str(values["name"] or "").strip() or row.name
    if "description" in values:
        row.description = values["description"] or None
    if "starts_on" in values:
        row.starts_on = values["starts_on"]
    if "ends_on" in values:
        row.ends_on = values["ends_on"]


PLAN: Final = resource(
    ContentPlan,
    create=_make_plan,
    change=_change_plan,
    refusals=(_NOT_THERE, _DATES),
)
