"""The two messages web chat sends, in texts an administrator may change,
switch off or put back.

An app composes ``module_with_web_chat_mail`` in place of the inbox's module
(it needs the messages module). Without it no code can be sent, so no address
is confirmed and nothing goes by mail.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime
from uuid import UUID

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_template_studio import (
    NOTICE_POINT,
    NoticeType,
    RenderedTemplate,
    get_by_slug,
    get_published,
    get_rule,
    render_published_parts,
    render_starting_text,
    starting_text,
)
from sqlalchemy.orm import Session

from dotmac_inbox.screens.manifest import module
from dotmac_inbox.webchat import codes, ports

CODE = NoticeType(
    may_opt_out=False,
    code=codes.MESSAGE,
    label="Web chat: code that confirms an address",
    variables=("entry", "minutes"),
    channels=("email", "sms"),
    category="security",
)
REPLY = NoticeType(
    code="inbox.web_chat_reply",
    label="Web chat: answer to a visitor who has left",
    variables=("reply", "from_name"),
    channels=("email",),
)
_TYPES = {notice.code: notice for notice in (CODE, REPLY)}
_TEXTS = (
    *(
        MessageText(
            CODE.code,
            "Your code",
            "Your code is {entry}. It works for {minutes} minutes.",
            channel,
        )
        for channel in CODE.channels
    ),
    MessageText(REPLY.code, "An answer to your chat", "{from_name}:\n\n{reply}"),
)


def _rendered(
    db: Session,
    tenant_id: UUID,
    notice: NoticeType,
    slug: str,
    channel: str,
    values: Mapping[str, str],
) -> RenderedTemplate | None:
    """The organisation's published template; until there is one, ours. One
    switched off stays off."""
    try:
        return render_published_parts(
            db, tenant_id, slug, channel, values, strict=True, with_html=False
        )
    except (NotFoundError, ConflictError):
        if slug != notice.default_template_slug:
            return None
    try:
        held = get_by_slug(db, tenant_id, slug, channel)
    except NotFoundError:
        held = None
    if held is not None and (
        not held.is_active or get_published(db, tenant_id, held.id)
    ):
        return None
    # one starting text a message: a text message says what the mail says
    text = starting_text(notice.code, channel) or starting_text(notice.code, "email")
    if text is None:
        return None
    return render_starting_text(
        db, tenant_id, notice.code, text.subject, text.body, values
    )


def send(
    db: Session,
    tenant_id: UUID,
    code: str,
    channel: str,
    address: str,
    values: Mapping[str, str],
    key: str,
    secret: str,
    until: datetime | None,
) -> bool:
    """``secret`` is stored sealed and put in only when the message is sent."""
    notice = _TYPES[code]
    rule = get_rule(db, tenant_id, notice)
    slug = rule.channels.get(channel)
    if not rule.enabled or not slug:
        return False
    if secret:
        values = {**values, "entry": "{secret}"}
    rendered = _rendered(db, tenant_id, notice, slug, channel, values)
    if rendered is None or (secret and "{secret}" not in rendered.text):
        return False
    create_dispatch(
        db,
        tenant_id,
        idempotency_key=key,
        on_conflict="return_existing",
        channel=channel,
        category=notice.category,
        address=address,
        template_provenance=f"template_studio:{slug}",
        subject=rendered.subject if channel == "email" else None,
        text=rendered.text,
        secret=secret,
        secret_until=until,
    )
    return True


ports.install_mailer(send)

module_with_web_chat_mail = replace(
    module,
    dependencies=(*module.dependencies, "template_studio"),
    contributions=(
        *module.contributions,
        *(Contribution(NOTICE_POINT, notice) for notice in (CODE, REPLY)),
        *(Contribution(MESSAGE_TEXTS_POINT, text) for text in _TEXTS),
    ),
)
