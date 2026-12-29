"""What an assembly declares once: workspaces, placement, kinds, previews, search."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_ui.entities import EntityLink, EntityRef, EntityTable
from dotmac_ui.navigation import Workspace
from dotmac_ui.previews import PreviewLoader, PreviewViewer

__all__ = [
    "ListAction",
    "MAX_HITS_PER_KIND",
    "MAX_QUERY_LENGTH",
    "MIN_QUERY_LENGTH",
    "SearchHit",
    "SearchProvider",
    "WorkspaceConfig",
    "match_rank",
]

MIN_QUERY_LENGTH = 2
MAX_HITS_PER_KIND = 5
MAX_QUERY_LENGTH = 100


@dataclass(frozen=True, slots=True)
class SearchHit:
    """One result. ``link`` is an ``EntityRef`` (resolved here against the viewer)
    or an already resolved ``EntityLink``; ``detail`` is a short secondary text."""

    link: EntityRef | EntityLink
    detail: str | None = None


#: ``(session, term, limit, viewer) -> hits``, best match first.
SearchFunction = Callable[[Any, str, int, PreviewViewer], Sequence[SearchHit]]


@dataclass(frozen=True, slots=True)
class SearchProvider:
    kind: str
    label: str
    permission: str
    search: SearchFunction

    def __post_init__(self) -> None:
        if not self.kind or not self.label or not str(self.permission).strip():
            raise ValueError("A search provider needs a kind, a label and a permission")


@dataclass(frozen=True, slots=True)
class ListAction:
    """A button the assembly puts at the head of a list, for people who hold its
    permission: where it goes is a route of the list's own module on the same
    surface (for example the module's "new" form). A module declares the list; the
    assembly declares what else is offered beside it."""

    list_code: str
    label: LocalizedText
    route: str
    permission: str

    def __post_init__(self) -> None:
        if not (self.list_code and self.route and self.permission):
            raise ValueError("A list action needs a list, a route and a permission")


@dataclass(frozen=True, slots=True)
class WorkspaceConfig:
    workspaces: Sequence[Workspace]
    placement: Mapping[str, str]  # menu entry code -> workspace code
    entities: EntityTable
    previews: Mapping[str, PreviewLoader] = field(default_factory=dict)
    search: Sequence[SearchProvider] = ()
    show_empty: bool = True
    list_actions: Sequence[ListAction] = ()


def match_rank(term: str, number: str | None, name: str | None) -> int | None:
    """Rank for a provider: 0 exact number, 1 number starts with, 2 name contains.

    ``None`` when the record does not match. Comparison ignores case.
    """
    needle = term.strip().casefold()
    if not needle:
        return None
    if number:
        value = number.strip().casefold()
        if value == needle:
            return 0
        if value.startswith(needle):
            return 1
    if name and needle in name.casefold():
        return 2
    return None
