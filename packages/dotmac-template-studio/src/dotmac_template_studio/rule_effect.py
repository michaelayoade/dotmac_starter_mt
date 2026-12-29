"""What an automation rule may have told: one message, by the notices road.

The kind of message is declared here like any other, so an administrator says
whether it is sent, over which channel and with which template.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final
from uuid import UUID

from dotmac_kernel.automation_port import About, Effect, EffectField, offer_effect
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText

from dotmac_template_studio.notice_service import raise_notice
from dotmac_template_studio.notices import NOTICE_POINT, NoticeType

RULE_MESSAGE: Final = NoticeType(
    code="template_studio.rule_message",
    label="Message from an automation",
    variables=("subject", "text", "record", "rule"),
    audiences=("rule_person",),
    outside=(),
    channels=("screen",),
)
RULE_CONTRIBUTIONS: Final = (
    Contribution(NOTICE_POINT, RULE_MESSAGE),
    Contribution(
        MESSAGE_TEXTS_POINT,
        MessageText(RULE_MESSAGE.code, "{subject}", "{text}", "screen"),
    ),
)


def _send(ctx: ListContext, about: About, values: Mapping[str, str], key: str) -> str:
    try:
        person = UUID(values.get("person", ""))
    except ValueError:
        raise BadRequestError("Choose who is told.") from None
    made = raise_notice(
        ctx.db,
        ctx.tenant_id,
        RULE_MESSAGE,
        key=key,
        values={
            "subject": values.get("subject", ""),
            "text": values.get("text", ""),
            "record": about.title,
            "rule": about.rule_name,
        },
        audiences={"rule_person": [person]},
        now=ctx.now,
    )
    if not made:
        raise BadRequestError("Nothing was sent: see the messages of this kind.")
    return "Message made."


offer_effect(
    Effect(
        code="notice",
        label="Send a message",
        right="template_studio.notices.manage",
        fields=(
            EffectField("person", "To", kind="person"),
            EffectField("subject", "Subject"),
            EffectField("text", "Text", kind="long"),
        ),
        run=_send,
    )
)

__all__ = ["RULE_CONTRIBUTIONS", "RULE_MESSAGE"]
