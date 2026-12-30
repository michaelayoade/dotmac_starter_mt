"""Reviews people left about the company, taken in as items of the inbox.

One review is one item on the ``review`` channel, kept by the platform's own id,
so a changed review lands on the same item and what it said before stays. It is
assigned and labelled like any conversation. No customer is guessed from the
author's name: a person links one. Nothing is answered from here.

The integrator reads the platform and hands each review over in its own task.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy.orm import Session

from dotmac_inbox.lifecycle import Direction
from dotmac_inbox.service import create_conversation, record_message
from dotmac_inbox.threading import InboundIdentity

CHANNEL: Final = "review"
CAPABILITY_ID: Final = "reviews.receive.v1"

_SAID: dict[str, Any] = {"type": "string", "minLength": 1}
#: What a connector that reads reviews emits. A published schema is never
#: edited: a change is a new ``.vN`` id.
REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["platform", "account", "review_id", "updated_at"],
    "properties": {
        "platform": _SAID,
        "account": _SAID,
        "review_id": _SAID,
        "stars": {"type": ["integer", "null"], "minimum": 1, "maximum": 5},
        "text": {"type": "string"},
        "author": {"type": "string"},
        "created_at": {"type": "string"},
        "updated_at": _SAID,
        "replied": {"type": "boolean"},
    },
}


class NotTaken(ValueError):
    """A review the inbox can't hold. Raised, so it is set aside and shown."""


def _text(value: object, limit: int) -> str:
    return str(value or "").replace("\x00", "").strip()[:limit]


def _when(said: str) -> datetime:
    try:
        found = datetime.fromisoformat(said.replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(UTC)
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def apply(db: Session, record: Any) -> None:
    said = record.payload
    platform = _text(said.get("platform"), 40)
    account = _text(said.get("account"), 100)
    review = _text(said.get("review_id"), 300)
    changed = _text(said.get("updated_at"), 40)
    if not (platform and account and review and changed):
        raise NotTaken("the review names no platform, place, id or time")
    stars = said.get("stars")
    if not isinstance(stars, int) or not 1 <= stars <= 5:
        stars = None
    body = _text(said.get("text"), 20000)
    subject = " · ".join(
        part
        for part in (
            f"{stars} of 5" if stars else "",
            _text(said.get("author"), 120),
        )
        if part
    )
    identity = InboundIdentity(
        channel=CHANNEL,
        account_scope=f"{platform}:{account}",
        contact=review,
        body=body or "(no words)",
        # a digest: a long id must not cut the time off the key
        supplied_message_ref=hashlib.sha256(f"{review}:{changed}".encode()).hexdigest(),
    )
    row = create_conversation(db, tenant_id=record.tenant_id, identity=identity)
    occurred = _when(changed)
    # an older state arriving late changes nothing shown
    if row.last_message_at is None or occurred >= _aware(row.last_message_at):
        row.stars = stars
        row.subject = subject[:255] or None
    record_message(
        db,
        tenant_id=record.tenant_id,
        conversation_id=row.id,
        identity=identity,
        direction=Direction.INBOUND,
        occurred_at=occurred,
    )
    db.flush()


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


__all__ = [
    "CAPABILITY_ID",
    "CHANNEL",
    "REVIEW_SCHEMA",
    "NotTaken",
    "apply",
]
