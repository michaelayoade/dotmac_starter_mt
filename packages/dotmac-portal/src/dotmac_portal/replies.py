"""A module's way for a signed-in outsider to write on a record of theirs.

The portal asks only for a record it has just shown to them, so ``save`` never
sees anyone else's. ``token`` is the form's own: saved once, however often sent.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.lists import ListContext
from dotmac_kernel.web_surfaces import LocalizedText
from fastapi.responses import Response

#: Where a module gives the way of one kind; one way per kind.
REPLY_POINT: Final = "portal.reply"
MAX_LENGTH = 5000
#: The most files one reply carries.
MAX_FILES = 5
#: ``(lock) -> None``: raises unless the record is still the sender's.
Theirs = Callable[[bool], None]


@dataclass(frozen=True, slots=True)
class Reply:
    label: LocalizedText
    #: ``(ctx, record_id, text, token, files, theirs)``; a refusal raises
    #: ``ActionRefused`` and saves nothing.
    save: Callable[[ListContext, UUID, str, str, Sequence[bytes], Theirs], None]
    #: The file endings it takes; none: text only.
    accept: str = ""
    #: ``(ctx, record_id)``: ``(file id, name)`` of what this person sent.
    sent: Callable[[ListContext, UUID], Sequence[tuple[UUID, str]]] | None = None
    #: ``(ctx, record_id, file_id, theirs)``: that file as a download.
    fetch: Callable[[ListContext, UUID, UUID, Theirs], Response] | None = None
    #: Where a new record of theirs may carry files: what they are sent under,
    #: as its first answer. Same types and limits as any answer.
    opening: LocalizedText | None = None
    #: The kind of record it answers, which a contribution says.
    code: str = field(kw_only=True)


def reply_of(kind: str) -> Reply | None:
    """The way of this kind from the modules that are on; none: no reply."""
    return next(
        (
            entry
            for entry in active_contributions(REPLY_POINT)
            if isinstance(entry, Reply) and entry.code == kind
        ),
        None,
    )
