"""Quick View contract: the read-only facts shown for one record.

Pure data. A loader reads stored state only and returns ``None`` for a record
that does not exist or is outside the viewer's scope; the route answers both
with the same 404. Loaders are held by the app (there is no global registry
here), and the database session is typed ``Any`` so this module imports no ORM.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from dotmac_ui.entities import EntityRef
from dotmac_ui.relations import Relation
from dotmac_ui.values import StateValue, StatusView

__all__ = [
    "MAX_FACTS",
    "Fact",
    "FactFormat",
    "PreviewLoader",
    "PreviewViewer",
    "RecordPreview",
]

MAX_FACTS = 8
FactFormat = Literal["text", "money", "date", "status", "entity"]
_FORMATS = frozenset({"text", "money", "date", "status", "entity"})


@dataclass(frozen=True, slots=True)
class Fact:
    label: str
    value: StateValue
    format: FactFormat = "text"

    def __post_init__(self) -> None:
        if self.format not in _FORMATS:
            raise ValueError(f"Unknown fact format {self.format!r}")
        if (
            self.format == "entity"
            and self.value.is_present
            and not isinstance(self.value.value, EntityRef)
        ):
            raise ValueError("An entity fact carries an EntityRef")
        if (
            self.format == "status"
            and self.value.is_present
            and not isinstance(self.value.value, StatusView)
        ):
            raise ValueError("A status fact carries a StatusView")


@dataclass(frozen=True, slots=True)
class RecordPreview:
    ref: EntityRef
    status: StatusView | None
    facts: tuple[Fact, ...]  # at most 8
    relations: tuple[Relation, ...] = ()

    def __post_init__(self) -> None:
        if len(self.facts) > MAX_FACTS:
            raise ValueError(f"A preview shows at most {MAX_FACTS} facts")


@dataclass(frozen=True, slots=True)
class PreviewViewer:
    """Who is asking: the principal and a permission check supplied by the app."""

    principal_id: str
    holds: Callable[[str], bool]


#: ``(session, record_id, viewer) -> RecordPreview | None``
PreviewLoader = Callable[[Any, str, PreviewViewer], RecordPreview | None]
