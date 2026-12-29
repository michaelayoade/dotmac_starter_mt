"""The name a visitor sees beside an answer: the one the member of staff chose,
else the team's, else the organisation's choice. Their record's full name is
shown only where the organisation allows full names and the person chose it."""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.models import Party
from sqlalchemy.orm import Session

from dotmac_inbox.models import WebChat, WebChatName
from dotmac_inbox.webchat import ports, settings


class NameRefused(ValueError):
    """The name is the person's full name, and those are not allowed."""


def _allowed(db: Session, tenant_id: UUID) -> bool:
    return bool(settings.chosen(db, tenant_id, settings.FULL_NAMES))


def _is_full(name: str, full: str | None) -> bool:
    # A single word is a first name already.
    return bool(name and full and len(full.split()) > 1 and _same(name, full))


def _same(one: str, other: str) -> bool:
    return " ".join(one.split()).casefold() == " ".join(other.split()).casefold()


def choose(db: Session, tenant_id: UUID, party_id: UUID, name: str) -> None:
    """Keep a person's chosen name; empty takes it away again."""
    name = " ".join(name.replace("\x00", "").split())[:60]
    full = db.scalar(
        sa.select(Party.display_name).where(
            Party.tenant_id == tenant_id, Party.id == party_id
        )
    )
    if _is_full(name, full) and not _allowed(db, tenant_id):
        raise NameRefused(name)
    row = db.scalar(
        sa.select(WebChatName)
        .where(WebChatName.tenant_id == tenant_id, WebChatName.party_id == party_id)
        .with_for_update()
    )
    if not name:
        if row is not None:
            db.delete(row)
    elif row is None:
        db.add(WebChatName(tenant_id=tenant_id, party_id=party_id, display_name=name))
    else:
        row.display_name = name
    db.flush()


def _team(db: Session, tenant_id: UUID, conversation_id: UUID) -> str:
    """The team's name as first told in this chat."""
    chat = db.scalar(
        sa.select(WebChat).where(
            WebChat.tenant_id == tenant_id,
            WebChat.conversation_id == conversation_id,
        )
    )
    if chat is not None and chat.team_shown:
        return chat.team_shown
    name = ports.team_name(db, tenant_id, conversation_id) or str(
        settings.chosen(db, tenant_id, settings.TEAM_NAME)
    )
    if chat is not None:
        chat.team_shown = name[:160]
    return name


def shown(
    db: Session, tenant_id: UUID, conversation_id: UUID, authors: Iterable[UUID | None]
) -> dict[UUID | None, str]:
    """Each author's name as the visitor is told it."""
    wanted = set(authors)
    chosen: dict[UUID | None, str] = {
        row[0]: row[1]
        for row in db.execute(
            sa.select(WebChatName.party_id, WebChatName.display_name).where(
                WebChatName.tenant_id == tenant_id,
                WebChatName.party_id.in_([one for one in wanted if one]),
            )
        )
    }
    if chosen and not _allowed(db, tenant_id):
        # one chosen while full names were allowed is not shown once they aren't
        for party_id, full in db.execute(
            sa.select(Party.id, Party.display_name).where(
                Party.tenant_id == tenant_id, Party.id.in_(list(chosen))
            )
        ).all():
            if _is_full(chosen[party_id], full):
                del chosen[party_id]
    if wanted - chosen.keys():
        other = _team(db, tenant_id, conversation_id)
        chosen.update({one: other for one in wanted - chosen.keys()})
    return chosen
