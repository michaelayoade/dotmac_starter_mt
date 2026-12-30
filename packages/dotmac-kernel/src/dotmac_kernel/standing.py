"""What still stands before something is closed.

A module that closes something (a month, a customer) declares an extension
point; each module with something open contributes a target to it:

    label: str                       what these are, in words
    right: str                       who may see them one by one
    level: SettingSpec[str] | None   "nothing", "warn" or "block"; None is warn
    open_in(db, tenant_id, *about)   -> [(words, record kind or "", id or "")]

``about`` is what is being closed, the same for every target of one point. A
target that cannot answer raises, so the close does not happen.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy.orm import Session

from dotmac_kernel.contributions import held_by
from dotmac_kernel.records import Entry, EntryLink
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict

NOTHING: Final = "nothing"
WARN: Final = "warn"
BLOCK: Final = "block"
#: Lines of one kind that are named; the rest are counted.
SHOWN: Final = 50


@dataclass(frozen=True)
class Standing:
    code: str
    label: str
    right: str
    level: str
    items: Sequence[tuple[str, str, str]]


def standing(
    db: Session,
    tenant_id: UUID,
    sources: Sequence[tuple[str, Any]],
    *about: Any,
) -> list[Standing]:
    """Every kind with something open, less those set to "nothing".
    ``sources`` are (code, target)."""
    out = []
    for code, source in sources:
        level = (
            WARN
            if source.level is None
            else str(
                resolve_strict(db, source.level, scope=SettingScope.tenant(tenant_id))
            )
        )
        if level == NOTHING:
            continue
        items = source.open_in(db, tenant_id, *about)
        if items:
            out.append(Standing(code, source.label, source.right, level, items))
    return out


def source_of(point: str, entry: Any) -> Any:
    """The source an entry of ``point`` gives; where its module is switched off
    (a guard is still asked), its label says who holds it."""
    who = held_by(point, entry)
    return _Held(entry.target, who) if who else entry.target


class _Held:
    def __init__(self, source: Any, who: str) -> None:
        self._source = source
        self.label = f"{source.label} ({who.rstrip('.')})"

    def __getattr__(self, name: str) -> Any:
        return getattr(self._source, name)


def why_not(found: Sequence[Standing], opening: str) -> str | None:
    """The kinds that are set to stop the close, after ``opening``."""
    stopping = [f"{x.label} ({len(x.items)})" for x in found if x.level == BLOCK]
    return f"{opening}: {', '.join(stopping)}." if stopping else None


def entries(
    found: Sequence[Standing],
    may: Callable[[str], bool],
    when: datetime,
    *,
    limit: int,
    offset: int,
    labelled: bool = False,
) -> list[Entry]:
    """A record page's section. Who may not see a kind's records (``may`` of its
    right) sees how many there are. ``labelled`` names the kind on each line."""
    out = []
    for kind in found:
        badge = "stops the close" if kind.level == BLOCK else "open"
        if not may(kind.right):
            words = f"{kind.label}: {len(kind.items)}"
            out.append(Entry(kind.code, when, "", words, badge=badge))
            continue
        who = kind.label if labelled else ""
        for number, (text, record, item_id) in enumerate(kind.items[:SHOWN]):
            link = EntryLink(kind=record, id=item_id) if record and item_id else None
            line = f"{kind.code}:{number}"
            out.append(Entry(line, when, who, text, badge=badge, link=link))
    return out[offset : offset + limit]


__all__ = [
    "BLOCK",
    "NOTHING",
    "SHOWN",
    "Standing",
    "WARN",
    "entries",
    "standing",
    "why_not",
]
