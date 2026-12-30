"""Relationship panel contract: what a record is connected to.

Pure data. The owning service builds each :class:`Relation` from one list query,
so the count and the link it opens name the same records. A relation the viewer
may not read is left out entirely; a failed read carries
``StateValue.unavailable()``, never a zero.
"""

from __future__ import annotations

from dataclasses import dataclass

from dotmac_ui.entities import EntityLink
from dotmac_ui.values import StateValue

__all__ = ["MAX_RELATION_RECORDS", "Relation"]

MAX_RELATION_RECORDS = 5


def _is_local_path(href: str) -> bool:
    return href.startswith("/") and not href.startswith("//") and "\\" not in href


@dataclass(frozen=True, slots=True)
class Relation:
    key: str
    label: str
    count: StateValue | None
    href: str | None
    records: tuple[EntityLink, ...] = ()  # direct shortcuts, at most 5
    no_count_reason: str | None = None

    def __post_init__(self) -> None:
        if not self.key or not self.label:
            raise ValueError("A relation needs a key and a label")
        if len(self.records) > MAX_RELATION_RECORDS:
            raise ValueError(
                f"A relation lists at most {MAX_RELATION_RECORDS} shortcuts"
            )
        if self.href is not None and not _is_local_path(self.href):
            raise ValueError("A relation links to a page of this app only")
        if self.count is not None and self.no_count_reason:
            raise ValueError("A relation with a count has no reason to omit it")
