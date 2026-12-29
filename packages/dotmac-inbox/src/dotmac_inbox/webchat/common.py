"""The small things every visitor call does with what it was given."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.orm import Session

from dotmac_inbox.webchat import ports


def digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def said_text(value: object, limit: int) -> str:
    return str(value or "").replace("\x00", "")[:limit].strip()


def chat_off(db: Session, tenant_id: UUID) -> bool:
    """No website can be answered: visitors read nothing of what staff write."""
    return not ports.reachable(db, tenant_id)
