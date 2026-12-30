"""The register of how modules' records hang together.

Worked out from the loaded definitions and manifests each time and stored
nowhere, so there is no second list to keep. A relationship's name,
``type:module.kind.column>target``, is lasting: tests hang on it.

Rows come from the definitions and from what manifests declare: actions asked,
event handlers, record buttons, related lists (``relations``, a record's
panels), contributions to another module's list, fields added to another's
data, and the steps that book. What is done rather than declared only its
module can show (``testing.relationship_conformance``).

``need`` keeps three things apart: the kernel's own abilities (places, the
books, party records), needed modules (dependencies) and optional partners
(``works_with``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa

from dotmac_kernel import doctype
from dotmac_kernel.contributions import Check
from dotmac_kernel.doctype_resource import all_resources
from dotmac_kernel.models import Base
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.outbox_event_types import KERNEL_EVENT_TYPES
from dotmac_kernel.report_declarations import ReportDefinition

TYPES = (
    "link",
    "child",
    "details",
    "related",
    "extension",
    "shared",
    "action",
    "event",
    "application",
    "button",
)
_FLOW_POINTS = ("integration.flows", "integration.callbacks")
#: The kinds of extension; each has its own thing to prove.
EXTENSIONS = (
    "added_fields",
    "record_button",
    "check",
    "report",
    "bookkeeping_rule",
    "entry",
)


@dataclass(frozen=True, slots=True)
class Relationship:
    id: str
    type: str
    #: The declaring module and its end.
    module: str
    source: str
    column: str
    #: The other end, and the module that owns it.
    target: str
    target_module: str
    #: "own", "required", "optional", "kernel" or "undeclared".
    need: str = "own"
    #: "" for types that are no column.
    cardinality: str = ""
    read: str = ""
    write: str = ""
    #: Read from a database key: an end is a table that is no kind, so no
    #: definition can play it.
    from_key: bool = False
    #: For an extension: which kind (``EXTENSIONS``). Empty for other types.
    sort: str = ""


def _manifests(source: Any) -> tuple[Any, ...]:
    """The manifests of an assembly, a module registry, a mapping or a list;
    none from anything else (a record registry: the definitions say the rest)."""
    if source is None:
        return ()
    found = getattr(source, "modules", None) or getattr(source, "_order", None)
    if found is None and isinstance(source, Mapping):
        found = tuple(source.values())
    if found is None and isinstance(source, list | tuple):
        found = source
    return tuple(
        m if isinstance(m, ModuleManifest) else ModuleManifest.from_feature(m)
        for m in found or ()
    )


def _module_of(kind: doctype.Kind) -> str:
    return kind.read.split(".", 1)[0]


def declared_kinds() -> dict[str, tuple[doctype.Kind, sa.Table]]:
    """Kind code to its declaration and table."""
    out = {}
    for code in sorted(doctype._KINDS):
        found = doctype.kind_named(code)
        assert found is not None
        out[code] = found
    return out


def _dotted(kind: doctype.Kind) -> str:
    return f"{_module_of(kind)}.{kind.code}"


def relationships(source: Any = None) -> tuple[Relationship, ...]:
    """Every relationship of the loaded definitions; with the app's manifests
    (or its assembly) also whether each is required, and the event, action and
    application ones a manifest says."""
    manifests = {m.code: m for m in _manifests(source)}
    kinds = declared_kinds()
    out: dict[str, Relationship] = {}

    def kernel_record(target: str) -> bool:
        """Whether this very record (``module.kind``, or a command of it) is one
        the kernel itself supplies, as places and regions are."""
        parts = target.split(".")
        if len(parts) < 2 or parts[1] not in kinds:
            return False
        return _dotted(kinds[parts[1]][0]) == ".".join(parts[:2]) and _kernel_held(
            parts[1]
        )

    def need(module: str, other: str, held: bool = False) -> str:
        """``held``: the declaration says the record is the kernel's."""
        if other == module:
            return "own"
        if other == "kernel":
            return "kernel"
        if not manifests:
            return ""  # not known from the definitions alone
        manifest = manifests.get(module)
        required = (
            *getattr(manifest, "dependencies", ()),
            *getattr(manifest, "tenant_dependencies", ()),
            *getattr(manifest, "joins", ()),
        )
        if other in required:
            return "required"
        if other in getattr(manifest, "works_with", ()):
            return "optional"
        return "kernel" if held else "undeclared"

    def add(
        kind_of_link: str,
        module: str,
        source_code: str,
        column: str,
        target: str,
        target_module: str,
        held: bool = False,
        **more: Any,
    ) -> None:
        name = f"{kind_of_link}:{source_code}.{column}>{target}"
        out[name] = Relationship(
            name,
            kind_of_link,
            module,
            source_code,
            column,
            target,
            target_module,
            need(module, target_module, held or kernel_record(target)),
            **more,
        )

    linked: dict[str, set[str]] = {}
    for code, (kind, table) in kinds.items():
        module = _module_of(kind)
        if manifests and module not in manifests:
            continue
        for column in table.columns:
            said = doctype.field_of(column)
            if said is None:
                continue
            if said.of:  # optional: in the register with its module off too
                other, code_of = said.of.split(".")
                found = kinds.get(code_of)
                add(
                    "link",
                    module,
                    _dotted(kind),
                    column.name,
                    said.of if found is None else _dotted(found[0]),
                    other,
                    cardinality="optional",
                    read=kind.read,
                    write=kind.change,
                )
                continue
            name = said.link or (said.outside.kind if said.outside else "")
            if not name or name not in kinds:
                continue
            target = kinds[name][0]
            held = bool(said.outside and said.outside.module == "kernel")
            ends = (*kind.parents, kind.other_end)
            if column.name in ends:
                type_ = "details" if kind.also or kind.other_end else "child"
            else:
                type_ = "link"
            if type_ == "link" or column.name == kind.other_end:
                linked.setdefault(name, set()).add(
                    f"{module}\t{code}\t{column.name}\t{'kernel' if held else ''}"
                )
            add(
                type_,
                module,
                _dotted(kind),
                column.name,
                _dotted(target),
                _module_of(target),
                held,
                cardinality="optional" if column.nullable else "one",
                read=kind.read,
                write=kind.change,
            )
        extends = kind.extends
        if extends and extends.kind in kinds:
            owner = kinds[extends.kind][0]
            add(
                "extension",
                module,
                _dotted(kind),
                "id",
                _dotted(owner),
                _module_of(owner),
                cardinality="one",
                read=kind.read,
                write=kind.change,
                sort="added_fields",
            )
        for action in kind.lifecycle.actions:
            for asked in action.asks:
                add(
                    "action",
                    module,
                    _dotted(kind),
                    action.code,
                    asked,
                    asked.split(".", 1)[0],
                    write=action.right,
                )
    # A kind two or more modules link to is a shared reference.
    for name, uses in linked.items():
        users = [use.split("\t") for use in sorted(uses)]
        if len({module for module, *_ in users}) < 2:
            continue
        target = kinds[name][0]
        for module, code, column_name, kernel in users:
            if module != _module_of(target):
                add(
                    "shared",
                    module,
                    f"{module}.{code}",
                    column_name,
                    _dotted(target),
                    _module_of(target),
                    bool(kernel),
                )
    # The side that holds the link says it is a list on the other's page.
    for item in all_resources():
        kind = item.model.__kind__
        for shown in item.data.columns:
            panel = getattr(shown, "panel", None)
            record = getattr(shown, "record", None)
            if panel and record:
                add(
                    "related",
                    _module_of(kind),
                    _dotted(kind),
                    shown.name,
                    record,
                    record.split(".", 1)[0],
                )
    _from_manifests(manifests, out, add)
    _from_steps(manifests, kinds, add)
    _from_keys(manifests, kinds, out)
    return tuple(out[name] for name in sorted(out))


def _kernel_held(code: str) -> bool:
    return doctype._KINDS[code][1].__module__.startswith("dotmac_kernel.")


def _from_steps(
    manifests: Mapping[str, Any],
    kinds: Mapping[str, tuple[doctype.Kind, sa.Table]],
    add: Any,
) -> None:
    """A step that books puts a module's rule into the books (a kernel port)."""
    from dotmac_kernel.record_actions import books

    for code, (kind, _) in kinds.items():
        module = _module_of(kind)
        if manifests and module not in manifests:
            continue
        for action in kind.lifecycle.actions:
            if books(doctype._KINDS[code][1], action.code):
                add("extension", module, _dotted(kind), action.code,
                    "kernel.ledger", "kernel", write=action.right,
                    sort="bookkeeping_rule")  # fmt: skip


def _from_manifests(
    manifests: Mapping[str, Any], out: Mapping[str, Relationship], add: Any
) -> None:
    owners = {
        event: code
        for code, manifest in manifests.items()
        for event in getattr(manifest, "outbox_event_types", ())
    }
    points = {
        point.name: (code, point.key)
        for code, manifest in manifests.items()
        for point in getattr(manifest, "extension_points", ())
    }
    records = {
        spec.kind: code
        for code, manifest in manifests.items()
        for spec in getattr(manifest, "records", ())
    }
    for code, manifest in manifests.items():
        for dataset in getattr(manifest, "datasets", ()):
            for shown in dataset.columns:
                panel = getattr(shown, "panel", None)
                record = getattr(shown, "record", None)
                if panel and record and "." in dataset.code:
                    add(
                        "related",
                        code,
                        dataset.code,
                        shown.name,
                        record,
                        record.split(".", 1)[0],
                    )
        for handler in getattr(manifest, "event_handlers", ()):
            owner = owners.get(handler.event_type, "")
            if handler.event_type in KERNEL_EVENT_TYPES:
                owner = "kernel"
            owner = owner or handler.event_type.split(".", 1)[0]
            if owner != code:
                add("event", code, f"{code}.handler", handler.name,
                    handler.event_type, owner)  # fmt: skip
        said = {r.target for r in out.values() if r.module == code}
        for asked in getattr(manifest, "asks", ()):
            if asked not in said:
                add("action", code, f"{code}.module", "asks", asked,
                    asked.split(".", 1)[0])  # fmt: skip
        for button in getattr(manifest, "record_buttons", ()):
            # "*" is every record, and names no module.
            owner = "kernel" if button.of == "*" else records.get(button.of, "")
            if owner and owner != code:
                add("extension", code, f"{code}.button", button.key, button.of,
                    owner, sort="record_button")  # fmt: skip
        for contribution in getattr(manifest, "contributions", ()):
            point = contribution.point
            owner, key = points.get(point, (point.partition(".")[0], "code"))
            entry = contribution.entry
            if point in _FLOW_POINTS:
                add("application", code, f"{code}.{point.rsplit('.', 1)[1]}",
                    getattr(entry, "code", ""), "integration",
                    "integration")  # fmt: skip
            elif owner != code:
                add("extension", code, f"{code}.check", entry_name(entry, key),
                    point, owner, sort=_sort_of(entry))  # fmt: skip
        for added in getattr(manifest, "added_fields", ()):
            owner = added.dataset.partition(".")[0]
            if owner != code:
                add("extension", code, f"{code}.fields", added.model.__tablename__,
                    added.dataset, owner, sort="added_fields")  # fmt: skip
        for rel in getattr(manifest, "relations", ()):
            # "a customer has tickets": a list opened for one record
            owner = records.get(rel.of) or _held_by(rel.of)
            if owner:
                add("related", code, rel.list_code, rel.filter, f"{owner}.{rel.of}",
                    owner, cardinality="many")  # fmt: skip
        for spec in getattr(manifest, "records", ()):
            for panel in (*spec.panels, *spec.optional_panels):
                owner = records.get(panel) or _held_by(panel)
                if owner:
                    add("related", code, f"{code}.{spec.kind}", f"panel_{panel}",
                        f"{owner}.{panel}", owner)  # fmt: skip


def entry_name(entry: object, key: str = "code") -> str:
    """What a contributed entry is called in its relationship's name."""
    found = getattr(entry, "code", "") or getattr(entry, key, "")
    return str(found or type(entry).__name__.lower())


def _held_by(kind_code: str) -> str:
    found = doctype.kind_named(kind_code)
    return "" if found is None else _module_of(found[0])


def _sort_of(entry: object) -> str:
    if isinstance(entry, Check):
        return "check"
    return "report" if isinstance(entry, ReportDefinition) else "entry"


def _from_keys(
    manifests: Mapping[str, Any],
    kinds: Mapping[str, tuple[doctype.Kind, sa.Table]],
    out: dict[str, Relationship],
) -> None:
    """A database key inside a module that no definition says: it says itself.
    ``child`` where the row goes with the other, else ``link``."""
    named = {table: _dotted(kind) for kind, table in kinds.values()}
    owned: dict[tuple[str | None, str], str] = {}
    for code, manifest in manifests.items():
        short = getattr(manifest, "short_code", None)
        for name in getattr(manifest, "tables", ()):
            owned[(f"mod_{short}", name)] = code
    for table in sorted(Base.metadata.tables.values(), key=lambda t: t.fullname):
        module = owned.get((table.schema, table.name))
        if module is None:
            continue
        for key in table.foreign_key_constraints:
            target = key.referred_table
            if owned.get((target.schema, target.name)) != module:
                continue
            columns = [c for c in key.column_keys if c != "tenant_id"]
            if len(columns) != 1 or (target is table and columns[0] == "id"):
                continue
            column = table.c[columns[0]]
            said = doctype.field_of(column)
            if (
                table in named
                and target in named
                and said is not None
                and (said.link or said.of or said.outside)
            ):
                continue  # the definition of the column says it
            type_ = "child" if (key.ondelete or "").upper() == "CASCADE" else "link"
            source = named.get(table, f"{module}.{table.name}")
            held = named.get(target, f"{module}.{target.name}")
            name = f"{type_}:{source}.{column.name}>{held}"
            out.setdefault(
                name,
                Relationship(
                    name,
                    type_,
                    module,
                    source,
                    column.name,
                    held,
                    module,
                    cardinality="optional" if column.nullable else "one",
                    from_key=True,
                ),
            )


def fixed_kinds() -> tuple[str, ...]:
    """Kinds with steps and no ``open=``: every field is fixed after the first
    status, on purpose or by oversight. Kinds no form writes are left out."""
    out = []
    for kind, table in declared_kinds().values():
        rules = doctype.rules_of(table)
        if rules is not None and not rules.forms:
            continue
        if kind.lifecycle.actions and not kind.lifecycle.open:
            out.append(_dotted(kind))
    return tuple(sorted(out))


def silent_ids(manifests: Any, metadata: sa.MetaData) -> dict[str, list[str]]:
    """Module code to the id columns that say nothing: no ``link``, no
    ``reference`` and no key in the database, as ``table.column``. The company's
    and the row's own id say themselves."""
    by_name: dict[str, list[sa.Table]] = {}
    for table in metadata.tables.values():
        by_name.setdefault(table.name, []).append(table)
    out: dict[str, list[str]] = {}
    for manifest in _manifests(manifests):
        schema = f"mod_{getattr(manifest, 'short_code', None)}"
        for name in sorted(getattr(manifest, "tables", ())):
            found = by_name.get(name, [])
            mine = [t for t in found if t.schema == schema] or found[:1]
            for table in mine:
                silent = [
                    f"{name}.{column.name}"
                    for column in table.columns
                    if _is_id(column) and not _says(column)
                ]
                if silent:
                    out.setdefault(manifest.code, []).extend(silent)
    return out


def _is_id(column: sa.Column[Any]) -> bool:
    return isinstance(column.type, sa.Uuid) and column.name not in {"id", "tenant_id"}


def _says(column: sa.Column[Any]) -> bool:
    if column.foreign_keys:
        return True
    said = doctype.field_of(column)
    return bool(said and (said.link or said.outside or said.reference))


__all__ = [
    "EXTENSIONS",
    "TYPES",
    "Relationship",
    "declared_kinds",
    "fixed_kinds",
    "relationships",
    "silent_ids",
]
