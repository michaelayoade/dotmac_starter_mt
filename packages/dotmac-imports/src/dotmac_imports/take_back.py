"""Undo of an applied import: what an owner says about a kind.

The engine asks the owner to judge each saved line, shows the count and the
refused records by name, and on one press takes back the rest.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    from dotmac_imports.kinds import KindContext


@dataclass(frozen=True, slots=True)
class Judged:
    """One record a line made or changed."""

    record_id: UUID
    name: str
    #: Why it is not taken back; empty when it can be.
    why: str = ""
    #: The record's version as it was judged; "" where it has none.
    version: str = ""


@dataclass(frozen=True, slots=True)
class TakeBack:
    """How one line of an applied import is taken back.

    ``judge`` gets what the writer stored for the lines saved at one time, their
    lists joined, and that time; it writes nothing. A record made: only if nobody
    changed or used it since. A field changed: back only if it still holds what
    the import wrote. Money, a number given out and a used record are refused, by
    name.
    ``back`` takes one judged record back by the owner's own command, given the
    key and the reason the person typed.
    """

    how: str
    #: The ordinary way to correct what is refused.
    instead: str
    judge: Callable[[KindContext, Mapping[str, object], datetime], Sequence[Judged]]
    back: Callable[[KindContext, Judged, str, str], None]
    #: What the record's history calls its kind.
    entity_type: str = "import_record"
    #: Only untouched drafts are taken back; a money kind may say no other.
    drafts_only: bool = False
    #: Locks these records until the save ends, before they are judged again.
    hold: Callable[[KindContext, Sequence[UUID]], None] | None = None


__all__ = ["Judged", "TakeBack"]
