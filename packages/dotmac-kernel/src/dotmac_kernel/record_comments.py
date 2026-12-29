"""Comments on any record.

A module that stores comments installs how they are listed and written; the
record pages ask here and name no module. Nothing installed: there are none.
The caller has already seen that this person may read, or change, the record.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from dotmac_kernel.lists import ListContext


class CommentRefused(ValueError):
    """The comment was not saved; the text says why."""


@dataclass(frozen=True)
class Comment:
    id: UUID
    written_by: UUID
    body: str
    #: The audiences besides staff it is shown to; none: staff only.
    audiences: tuple[str, ...]
    written_at: datetime
    edited: bool
    #: This reader may still change or remove it: their own, and recent.
    own: bool


@dataclass(frozen=True)
class CommentsRoad:
    #: Whether comments are on for this kind of record.
    on: Callable[[ListContext, str], bool]
    #: ``listed(ctx, kind, record_id, audience)``, oldest first; with an
    #: ``audience`` only those shown to it. ``kind`` is always the full name,
    #: ``module.kind``.
    listed: Callable[[ListContext, str, UUID, str], Sequence[Comment]]
    #: ``add(ctx, kind, record_id, body, audiences)``; the caller has refused
    #: an audience the kind is not shown to.
    add: Callable[[ListContext, str, UUID, str, Sequence[str]], None]
    #: ``hide(ctx, kind, record_id, comment_id)``: shown to no audience from
    #: now on, for good; who did it is in the history.
    hide: Callable[[ListContext, str, UUID, UUID], None]
    #: ``change(ctx, kind, record_id, comment_id, body)``; no body removes it.
    change: Callable[[ListContext, str, UUID, UUID, str | None], None]
    #: ``mention(ctx, kind, record_id, person_ids)``; the caller has seen that
    #: each of them may open the record. A mention never gives sight of it.
    mention: Callable[[ListContext, str, UUID, Sequence[UUID]], None]
    #: ``seen(ctx, kind, record_id)``: the reader opened it; their mentions
    #: there wait no longer.
    seen: Callable[[ListContext, str, UUID], None]


_ROAD: list[CommentsRoad] = []


def install_record_comments(road: CommentsRoad) -> None:
    _ROAD[:] = [road]


def record_comments_road() -> CommentsRoad | None:
    return _ROAD[0] if _ROAD else None


__all__ = [
    "Comment",
    "CommentRefused",
    "CommentsRoad",
    "install_record_comments",
    "record_comments_road",
]
