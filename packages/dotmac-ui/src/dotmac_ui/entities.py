"""Entity links: one place that decides whether a record reference is a link.

Pure: no database, no web framework. The service that loads a row builds an
:class:`EntityRef`; :meth:`EntityTable.resolve` turns it into an
:class:`EntityLink` for a viewer who holds a given set of permissions.
Templates never build record addresses themselves.

A reference becomes a link only when its kind is known, the id is well formed
and the viewer holds the permission of the page it opens. Otherwise the label is
drawn as plain text (``href`` is ``None``). Labels are carried verbatim and
escaped by the template; nothing here marks text safe.

There is no built-in list of kinds: each app builds its own table at start.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from urllib.parse import quote

__all__ = [
    "EntityKindSpec",
    "EntityLink",
    "EntityRef",
    "EntityTable",
    "KIND_PATTERN",
]

KIND_PATTERN = re.compile(r"[a-z_]{1,32}")
_PUBLIC_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def _local_path(path: str) -> bool:
    return (
        path.startswith("/")
        and not path.startswith("//")
        and "\\" not in path
        and not any(ord(char) < 32 for char in path)
    )


@dataclass(frozen=True, slots=True)
class EntityRef:
    """A named reference to one record, built by the service that loaded it."""

    kind: str
    id: str
    label: str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, str) or not KIND_PATTERN.fullmatch(self.kind):
            raise ValueError("A record kind is 1 to 32 characters from a-z and _")


@dataclass(frozen=True, slots=True)
class EntityKindSpec:
    """How one kind of record is opened.

    ``path`` is a local address holding ``{id}`` once. ``permission`` is the key
    the page's own route demands; it is required, never ``None``.
    ``peekable`` says a Quick View loader exists for the kind.
    """

    kind: str
    path: str
    permission: str
    peekable: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.kind, str) or not KIND_PATTERN.fullmatch(self.kind):
            raise ValueError("A record kind is 1 to 32 characters from a-z and _")
        if not self.permission or not str(self.permission).strip():
            raise ValueError(f"Kind {self.kind}: a permission is required")
        if not _local_path(self.path) or self.path.count("{id}") != 1:
            raise ValueError(
                f"Kind {self.kind}: path must be local and hold {{id}} once"
            )
        if self.path.replace("{id}", "").count("{") or self.path.count("}") != 1:
            raise ValueError(f"Kind {self.kind}: path holds only {{id}}")


@dataclass(frozen=True, slots=True)
class EntityLink:
    label: str
    href: str | None  # None: draw the label as plain text
    peek: str | None  # "<kind>:<id>" when Quick View can open it


def _clean_id(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    try:
        return str(uuid.UUID(text))
    except ValueError:
        pass
    return text if _PUBLIC_ID.fullmatch(text) else None


class EntityTable:
    """The record kinds of one app. Built once at start; read-only after."""

    def __init__(self, specs: Iterable[EntityKindSpec]) -> None:
        table: dict[str, EntityKindSpec] = {}
        for spec in specs:
            if spec.kind in table:
                raise ValueError(f"Kind {spec.kind} is declared twice")
            table[spec.kind] = spec
        self._specs = table

    @property
    def kinds(self) -> frozenset[str]:
        return frozenset(self._specs)

    def spec(self, kind: str) -> EntityKindSpec | None:
        return self._specs.get(kind)

    def peekable(self, kind: str) -> bool:
        spec = self._specs.get(kind)
        return bool(spec and spec.peekable)

    def require(self, kinds: Iterable[str]) -> None:
        """Fail at start when something names a kind this table does not hold."""
        missing = sorted(set(kinds) - set(self._specs))
        if missing:
            raise ValueError(f"Unknown record kinds: {', '.join(missing)}")

    def resolve(self, ref: EntityRef, holds: Callable[[str], bool]) -> EntityLink:
        """Link for ``ref`` when the viewer may open it, else the plain label."""
        label = str(ref.label or "").strip()
        spec = self._specs.get(ref.kind)
        if spec is None:
            return EntityLink(label, None, None)
        record_id = _clean_id(ref.id)
        if record_id is None or not holds(spec.permission):
            return EntityLink(label or ref.kind, None, None)
        href = spec.path.replace("{id}", quote(record_id, safe=""))
        peek = f"{spec.kind}:{record_id}" if spec.peekable else None
        return EntityLink(label or ref.kind, href, peek)
