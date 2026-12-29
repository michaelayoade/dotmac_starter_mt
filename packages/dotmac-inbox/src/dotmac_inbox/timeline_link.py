"""The conversations on a customer's timeline. Runs exactly while the inbox and
customers both run.

What this module says of a customer on their timeline (``customers.timeline``):
its own tables, one account, newest first.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from dotmac_customers.timeline import TIMELINE_POINT, Account, Moment, Source
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_inbox.models import Conversation


def _conversations(
    db: Session, a: Account, limit: int, offset: int
) -> Sequence[Moment]:
    """The subject only: what was said is read in the conversation."""
    when = func.coalesce(Conversation.last_message_at, Conversation.created_at)
    rows = db.execute(
        select(Conversation.id, when, Conversation.subject, Conversation.status)
        .where(Conversation.tenant_id == a.tenant_id, Conversation.customer_id == a.id)
        .order_by(when.desc(), Conversation.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return tuple(
        Moment(str(key), at, subject or "No subject", str(status).replace("_", " "))
        for key, at, subject, status in rows
    )


MESSAGES: Final = Source(
    "inbox.conversations", "conversation", "Messages", _conversations
)


module = ModuleManifest(
    code="inbox_customer_timeline",
    version="0.1.0",
    joins=("inbox", "customers"),
    effects=("none",),
    contributions=(
        Contribution(TIMELINE_POINT, Partner("inbox.conversations", MESSAGES)),
    ),
)

__all__ = ["module"]
