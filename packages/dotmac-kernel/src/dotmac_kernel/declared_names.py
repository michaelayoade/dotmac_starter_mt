"""The names a module writes of things declared elsewhere, judged at the start.

A guard that names a record kind, a right or a signal that does not exist
guards nothing and says nothing. An `ExtensionPoint` says which attributes of
its entries are such names (``names={"right": "right"}``); followers and event
handlers are judged here too.

A name of a module that is not in the application is no fault where the module
that writes it says it depends on, joins or works with that one. Everything
installed is judged, whether switched on or not, so that switching a module on
never stops the application. There is no exception list.

Import-safe: the record kinds are read when the names are asked.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from dotmac_kernel.modules import ModuleManifest

RECORD: Final = "record"
#: The record a kind of file hangs under: a page that takes files keeps them
#: under its page's code, never under its kind's second name.
FILES: Final = "files"
RIGHT: Final = "right"
#: A data object, or a kind of file.
DATA: Final = "data"
SIGNAL: Final = "signal"
EVENT: Final = "event"
#: The entry's own ``schema`` and this attribute are a mapped table.
TABLE: Final = "table"
#: A column of that table, by the entry's ``schema`` and ``table``.
COLUMN: Final = "column"
#: ``"entry:<point>"``: the key of an entry of that point.
ENTRY: Final = "entry:"
KINDS: Final = frozenset({RECORD, FILES, RIGHT, DATA, SIGNAL, EVENT, TABLE, COLUMN})

_SAID: Final = {
    RECORD: "record kind",
    FILES: "record that keeps files",
    RIGHT: "right",
    DATA: "data",
    SIGNAL: "signal",
    EVENT: "event",
}


def is_kind(kind: str) -> bool:
    return kind in KINDS or (kind.startswith(ENTRY) and len(kind) > len(ENTRY))


def _records(manifests: Sequence[ModuleManifest]) -> set[str]:
    """``module.kind`` of every mapped record kind and record page."""
    from dotmac_kernel.doctype import kinds_by_table
    from dotmac_kernel.doctype_resource import all_resources

    owners = {m.db_schema: m.code for m in manifests if m.db_schema}
    mapped = (
        (kind.code, model.__table__.schema) for kind, model in kinds_by_table().values()
    )
    return {item.code for item in all_resources()} | {
        f"{owners[schema]}.{code}" for code, schema in mapped if schema in owners
    }


def _file_records(manifests: Sequence[ModuleManifest]) -> set[str]:
    """`_records` without the second name of every record page that takes
    files: a guard asked under it would never be asked at all."""
    from dotmac_kernel.doctype_resource import all_resources

    owners = {m.db_schema: m.code for m in manifests if m.db_schema}
    pages = all_resources()
    second = set()
    for item in pages:
        kind = item.model.__kind__
        schema = item.model.__table__.schema
        if schema in owners and (
            kind.files is not None or any(s.attaches for s in kind.shown)
        ):
            second.add(f"{owners[schema]}.{kind.code}")
    return _records(manifests) - (second - {item.code for item in pages})


class Names:
    """What the modules of one application declare, to judge names by."""

    def __init__(
        self,
        manifests: Sequence[ModuleManifest],
        data: Iterable[str] = (),
        entries: Mapping[str, Iterable[str]] | None = None,
    ) -> None:
        from dotmac_kernel.outbox_event_types import KERNEL_EVENT_TYPES

        self.modules = {m.code: m for m in manifests}
        self._manifests = tuple(manifests)
        self._records: set[str] | None = None
        self._files: set[str] | None = None
        self._known: dict[str, set[str]] = {
            RIGHT: {p.code for m in manifests for p in m.permissions},
            DATA: set(data),
            SIGNAL: {s for m in manifests for s in m.signals},
            EVENT: set(KERNEL_EVENT_TYPES).union(
                *(m.outbox_event_types for m in manifests)
            ),
        }
        for point, keys in (entries or {}).items():
            self._known[f"{ENTRY}{point}"] = set(keys)

    def _declared(self, kind: str) -> set[str]:
        if kind == RECORD:
            if self._records is None:
                self._records = _records(self._manifests)
            return self._records
        if kind == FILES:
            if self._files is None:
                self._files = _file_records(self._manifests)
            return self._files
        return self._known.get(kind, set())

    def why(self, kind: str, name: str, by: ModuleManifest | None = None) -> str:
        """Why ``name`` can't stand, in words; "". ``by`` is who writes it."""
        if name in self._declared(kind):
            return ""
        owner = name.partition(".")[0]
        said = _SAID.get(kind, f"entry of {kind.removeprefix(ENTRY)}")
        if owner in self.modules:
            return f"no module declares the {said} {name!r}"
        if by is None or owner in (
            by.code,
            *by.dependencies,
            *by.tenant_dependencies,
            *by.works_with,
            *by.joins,
        ):
            return ""
        return (
            f"the {said} {name!r} is of {owner!r}, which is not in this "
            f"application, and {by.code!r} does not say it works with it"
        )

    def of_entry(
        self, names: Mapping[str, str], entry: Any, by: ModuleManifest
    ) -> list[tuple[str, str]]:
        """``(attribute, why)`` of each wrong name of one entry. An entry
        without an attribute is not asked it."""
        wrong = []
        for attr, kind in names.items():
            found = getattr(entry, attr, None)
            if found is None or found == "":
                continue
            for name in (found,) if isinstance(found, str) else found:
                if kind in (TABLE, COLUMN):
                    why = _no_table(kind, entry, name)
                else:
                    why = self.why(kind, name, by)
                if why:
                    wrong.append((attr, why))
        return wrong


def _no_table(kind: str, entry: Any, name: str) -> str:
    from dotmac_kernel.models import Base

    where = f"{entry.schema}.{name if kind == TABLE else entry.table}"
    table = Base.metadata.tables.get(where)
    if kind == TABLE:
        return "" if table is not None else f"there is no table {where!r}"
    # a missing table is said once, for the table
    if table is None or name in table.columns:
        return ""
    return f"the table {where!r} has no column {name!r}"


_INSTALLED: list[Names] = []


def install_names(names: Names) -> None:
    _INSTALLED[:] = [names]


def wrong_names(kind: str, names: Iterable[str]) -> list[str]:
    """Why each of ``names``, worked out while the application runs, can't
    stand. Nothing installed: nothing to judge by."""
    if not _INSTALLED:
        return []
    return [why for name in names if (why := _INSTALLED[0].why(kind, name))]


__all__ = [
    "COLUMN",
    "DATA",
    "ENTRY",
    "EVENT",
    "FILES",
    "KINDS",
    "RECORD",
    "RIGHT",
    "SIGNAL",
    "TABLE",
    "Names",
    "install_names",
    "is_kind",
    "wrong_names",
]
