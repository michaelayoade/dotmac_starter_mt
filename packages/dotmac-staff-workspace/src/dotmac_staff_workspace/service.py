"""Quick View and search decisions. No request object, no template."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from dotmac_kernel.deps import authorize_party
from dotmac_kernel.lists import Rights
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.permissions import UndeclaredPermissionError
from dotmac_ui.entities import EntityLink, EntityRef
from dotmac_ui.previews import PreviewViewer, RecordPreview

from dotmac_staff_workspace.config import (
    MAX_HITS_PER_KIND,
    MIN_QUERY_LENGTH,
    SearchHit,
    WorkspaceConfig,
)

__all__ = [
    "SearchGroup",
    "SearchResult",
    "entity_links",
    "holds_for",
    "load_preview",
    "peek_target",
    "run_search",
]


def holds_for(db: Any, tenant: Tenant, party: Party) -> Callable[[Rights], bool]:
    """Permission check for one request; each code is decided once."""
    seen: dict[str, bool] = {}

    def holds(code: str | tuple[str, ...]) -> bool:
        if not isinstance(code, str):
            return bool(code) and all(holds(one) for one in code)
        if code not in seen:
            try:
                seen[code] = authorize_party(db, tenant=tenant, party=party, code=code)
            except UndeclaredPermissionError:
                # A permission of a module this product does not install: nobody
                # holds it (a column gated on it is simply not shown).
                seen[code] = False
        return seen[code]

    return holds


def peek_target(
    config: WorkspaceConfig,
    kind: str,
    record_id: str,
    holds: Callable[[str], bool],
) -> tuple[str, str] | None:
    """``(page address, clean id)`` when the kind can be peeked and read, else None."""
    if not config.entities.peekable(kind) or kind not in config.previews:
        return None
    link = config.entities.resolve(EntityRef(kind, record_id, "record"), holds)
    if link.href is None or link.peek is None:
        return None
    return link.href, link.peek.split(":", 1)[1]


def load_preview(
    config: WorkspaceConfig,
    db: Any,
    kind: str,
    record_id: str,
    party: Party,
    holds: Callable[[str], bool],
) -> RecordPreview | None:
    viewer = PreviewViewer(str(party.id), holds)
    return config.previews[kind](db, record_id, viewer)


def entity_links(
    config: WorkspaceConfig,
    preview: RecordPreview,
    holds: Callable[[str], bool],
) -> dict[EntityRef, EntityLink]:
    links: dict[EntityRef, EntityLink] = {}
    for fact in preview.facts:
        if fact.format == "entity" and fact.value.is_present:
            ref = fact.value.value
            links[ref] = config.entities.resolve(ref, holds)
    return links


@dataclass(frozen=True, slots=True)
class SearchResult:
    link: EntityLink
    detail: str | None


@dataclass(frozen=True, slots=True)
class SearchGroup:
    kind: str
    label: str
    results: tuple[SearchResult, ...]


def run_search(
    config: WorkspaceConfig,
    db: Any,
    term: str,
    party: Party,
    holds: Callable[[str], bool],
) -> tuple[SearchGroup, ...]:
    """Groups for the kinds the person may read; a short term finds nothing."""
    if len(term) < MIN_QUERY_LENGTH:
        return ()
    viewer = PreviewViewer(str(party.id), holds)
    groups: list[SearchGroup] = []
    for provider in config.search:
        if not holds(provider.permission):
            continue
        hits: list[SearchHit] = list(
            provider.search(db, term, MAX_HITS_PER_KIND, viewer)
        )[:MAX_HITS_PER_KIND]
        results = []
        for hit in hits:
            link = (
                config.entities.resolve(hit.link, holds)
                if isinstance(hit.link, EntityRef)
                else hit.link
            )
            results.append(SearchResult(link, hit.detail))
        if results:
            groups.append(SearchGroup(provider.kind, provider.label, tuple(results)))
    return tuple(groups)
