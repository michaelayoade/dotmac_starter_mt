"""A page of one's own that is no record: the messages somebody was sent, the
choices somebody has made for themselves.

A module contributes an `OwnPage` to the portal's point (`OWN_PAGE_POINT`,
naming ``portal`` in ``works_with``) and the portal draws it: behind its own
sign-in, in its own menu, never kept by the browser. Every call gets the
context of the person who is signed in, and answers for that person only.

Import-safe: pure data."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from dotmac_kernel.web_surfaces import LocalizedText

#: The extension point the portal owns.
OWN_PAGE_POINT = "portal.own_page"


@dataclass(frozen=True, slots=True)
class OwnLine:
    """One thing on the page, to read."""

    title: str
    words: str
    at: datetime
    new: bool = False


@dataclass(frozen=True, slots=True)
class OwnTick:
    """One choice, on or off. ``value`` comes back when it is saved ticked."""

    value: str
    label: str
    on: bool


@dataclass(frozen=True)
class OwnPage:
    """A page is either read (``lines``) or ticked (``ticks`` and ``save``)."""

    #: ``module.name``: the page shows while that module is on.
    code: str
    label: LocalizedText
    #: The audiences whose portal has it (`web_surfaces`).
    audiences: tuple[str, ...]
    #: Its group in the portal's menu (`doctype.AREAS`).
    area: str = "me"
    #: ``lines(ctx, page)``: the page's lines, newest first, and whether there
    #: are older ones.
    lines: Callable[[Any, int], tuple[Sequence[OwnLine], bool]] | None = None
    #: ``mark_read(ctx)``: all of the person's lines are read.
    mark_read: Callable[[Any], None] | None = None
    #: ``ticks(ctx)``: the choices offered to the person, as they stand.
    ticks: Callable[[Any], Sequence[OwnTick]] | None = None
    #: ``save(ctx, ticked)``: only what `ticks` offers may be changed.
    save: Callable[[Any, frozenset[str]], None] | None = None

    def __post_init__(self) -> None:
        if (self.lines is None) == (self.ticks is None):
            raise ValueError(f"{self.code!r}: a page has lines or ticks, one of them")
        if (self.ticks is None) != (self.save is None):
            raise ValueError(f"{self.code!r}: ticks are saved, and only ticks")
        if self.mark_read is not None and self.lines is None:
            raise ValueError(f"{self.code!r}: only lines are read")
        if not self.audiences:
            raise ValueError(f"{self.code!r}: say whose portal has it")


__all__ = ["OWN_PAGE_POINT", "OwnLine", "OwnPage", "OwnTick"]
