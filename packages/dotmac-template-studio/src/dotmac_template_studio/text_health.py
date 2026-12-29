"""The health line for a message nobody has written."""

from __future__ import annotations

from collections.abc import Sequence

from dotmac_kernel.app_health import (
    NOT_WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
)
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_template_studio.models import NoticeMessage, Template
from dotmac_template_studio.notice_service import NO_TEXT, get_rule
from dotmac_template_studio.notices import installed_notices, starting_text


def _written(context: HealthContext, slug: str, channel: str) -> bool:
    return (
        context.db.scalar(
            select(Template.id).where(
                Template.tenant_id == context.tenant_id,
                Template.slug == slug,
                Template.channel == channel,
                Template.published_version.is_not(None),
            )
        )
        is not None
    )


def _missing(context: HealthContext) -> Sequence[HealthLine]:
    """One line for each kind of message that failed for want of a text and
    still has none; however many messages failed."""
    assert context.tenant_id is not None
    found = context.db.execute(
        select(
            NoticeMessage.notice_code,
            NoticeMessage.channel,
            NoticeMessage.created_at,
        )
        .where(
            NoticeMessage.tenant_id == context.tenant_id,
            NoticeMessage.reason == NO_TEXT,
        )
        .order_by(NoticeMessage.created_at)
    ).all()
    known = installed_notices()
    lines: dict[str, HealthLine] = {}
    for code, channel, since in found:
        notice = known.get(code)
        if notice is None or code in lines or starting_text(code, channel):
            continue
        rule = get_rule(context.db, context.tenant_id, notice)
        slug = rule.channels.get(channel)
        if not rule.enabled or slug is None or _written(context, slug, channel):
            continue
        lines[code] = HealthLine(notice.label, "No text", NOT_WORKING, since)
    return list(lines.values())


MISSING_TEXTS = HealthSection(
    "template_studio.texts",
    LocalizedText("template_studio.health.texts", "Messages without a text"),
    _missing,
    order=55,
    alarm="workday",
)

__all__ = ["MISSING_TEXTS"]
