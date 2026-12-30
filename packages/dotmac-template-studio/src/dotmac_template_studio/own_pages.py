"""A customer's "My messages" and "My notices", as a portal draws them
(`dotmac_kernel.own_pages`). Both are the signed-in person's own, so being
signed in is all they take."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from dotmac_kernel.own_pages import OwnLine, OwnPage, OwnTick
from dotmac_kernel.web_surfaces import CUSTOMER, LocalizedText

from dotmac_template_studio import notice_service
from dotmac_template_studio.mine import mark_read, messages_of
from dotmac_template_studio.notices import (
    installed_channels,
    installed_kinds,
)

_PER_PAGE = 25


def _lines(ctx: Any, page: int) -> tuple[list[OwnLine], bool]:
    rows = messages_of(
        ctx.db, ctx.tenant_id, UUID(ctx.actor_id), page=page, customer=True
    )
    return (
        [
            OwnLine(row.subject, row.body, row.visible_at, row.read_at is None)
            for row in rows[:_PER_PAGE]
        ],
        len(rows) > _PER_PAGE,
    )


def _read(ctx: Any) -> None:
    mark_read(ctx.db, ctx.tenant_id, UUID(ctx.actor_id), customer=True)


def _offered(ctx: Any) -> list[dict[str, object]]:
    return notice_service.preference_rows(
        ctx.db,
        ctx.tenant_id,
        UUID(ctx.actor_id),
        installed_kinds(),
        installed_channels(),
        customer=True,
    )


def _value(row: dict[str, object]) -> str:
    return f"{row['code']}|{row['channel']}"


def _ticks(ctx: Any) -> list[OwnTick]:
    return [
        OwnTick(_value(row), str(row["label"]), bool(row["on"]))
        for row in _offered(ctx)
    ]


def _save(ctx: Any, ticked: frozenset[str]) -> None:
    """Only the pairs the page offers are touched."""
    rows = _offered(ctx)
    offered = [(str(r["code"]), str(r["channel"])) for r in rows]
    wanted = [(str(r["code"]), str(r["channel"])) for r in rows if _value(r) in ticked]
    notice_service.set_preferences(
        ctx.db,
        ctx.tenant_id,
        UUID(ctx.actor_id),
        offered=offered,
        wanted=wanted,
    )


MY_MESSAGES = OwnPage(
    "template_studio.my_messages",
    LocalizedText("template_studio.page.my_messages", "My messages"),
    (CUSTOMER,),
    lines=_lines,
    mark_read=_read,
)
MY_NOTICES = OwnPage(
    "template_studio.my_notices",
    LocalizedText("template_studio.preferences_title", "My notices"),
    (CUSTOMER,),
    ticks=_ticks,
    save=_save,
)

PAGES = (MY_MESSAGES, MY_NOTICES)
