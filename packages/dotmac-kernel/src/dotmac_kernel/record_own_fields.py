"""Fields an organisation makes itself on a kind of record.

A module that keeps them installs the road; lists, filters, forms, record pages,
exports and imports ask here and name no module. Nothing installed, or a kind
that takes none: there are none.

An own field is something written beside a record. No command reads it: it never
chooses an amount, account, right, block or approval. Records of money, entries,
staff pay and numbered lines take none. A private field is on the record's page
and its form only, never in a list, a file or a filter.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from typing import Any
from uuid import UUID

from dotmac_kernel.dataset_query import (
    _QueryReader,
    _selectable,
    equals,
    field,
    query_dataset,
)
from dotmac_kernel.datasets import ColumnType, Dataset, Use
from dotmac_kernel.doctype import never_outward
from dotmac_kernel.lists import ListContext
from dotmac_kernel.web_surfaces import LocalizedText

#: The code own fields go by among a record's added parts.
OWN_BLOCK = "own"

TYPES = {
    "text": ColumnType.TEXT,
    "number": ColumnType.DECIMAL,
    "date": ColumnType.DATE,
    "yes_no": ColumnType.BOOLEAN,
    "choice": ColumnType.CHOICE,
}


@dataclass(frozen=True)
class OwnField:
    id: UUID
    #: Begins ``own_``.
    name: str
    label: str
    kind: str
    required: bool
    private: bool
    section: str
    #: The audiences besides staff that are shown it. None at the start.
    audiences: frozenset[str]
    #: ``(value id, name, offered)`` of a choice field's list.
    choices: tuple[tuple[str, str, bool], ...] = ()
    #: For a list that depends on another: that list's name, its values, and
    #: which of them each choice belongs to. Only the choice is stored.
    group: str = ""
    groups: tuple[tuple[str, str], ...] = ()
    group_of: Mapping[str, str] = dataclass_field(default_factory=dict)

    def shown(self, value: str) -> tuple[tuple[str, str], ...]:
        """``(heading, words)`` of a stored value, its group first."""
        held = value
        if self.kind == "yes_no":
            held = {"1": "Yes", "0": "No"}.get(value, value)
        elif self.kind == "choice":
            held = {key: name for key, name, _ in self.choices}.get(value, value)
        if not self.group:
            return ((self.label, held),)
        of = dict(self.groups).get(self.group_of.get(value, ""), "")
        return ((self.group, of), (self.label, held))


@dataclass(frozen=True)
class OwnFieldsRoad:
    #: ``fields(ctx, code)``: the fields in use on ``module.kind``, in order.
    fields: Callable[[ListContext, str], Sequence[OwnField]]
    #: ``source(ctx, field, primary)``: ``(joins, expression, group)`` that
    #: reads the field's value beside the table ``primary``; ``group`` is what
    #: it belongs to, for a list that depends on another, else ``None``.
    source: Callable[[ListContext, OwnField, Any], tuple[Sequence[Any], Any, Any]]
    #: ``read(ctx, code, record_id)``: ``{name: value as a form writes it}``.
    read: Callable[[ListContext, str, UUID], Mapping[str, str]]
    #: ``save(ctx, code, record_id, {name: text}, new)``: refused with
    #: ``FieldErrors``; whether anything changed. A field not named stays.
    save: Callable[[ListContext, str, UUID, Mapping[str, str], bool], bool]


_ROAD: list[OwnFieldsRoad] = []
_MONEY_ROWS: set[str] = set()


def install_own_fields(road: OwnFieldsRoad) -> None:
    _ROAD[:] = [road]


def own_fields_road() -> OwnFieldsRoad | None:
    return _ROAD[0] if _ROAD else None


def set_money_rows(tables: Collection[str]) -> None:
    """At composing: every table a module declares as holding money, stock or
    entries, or as reference data beside them."""
    _MONEY_ROWS.clear()
    _MONEY_ROWS.update(tables)


def takes_own_fields(model: Any) -> bool:
    kind = model.__kind__
    return not (
        kind.parent
        or kind.extends
        or kind.staff_money
        or kind.no_own_fields
        or never_outward(kind.code)
        or model.__table__.name in _MONEY_ROWS
    )


def changeable(resource: Any) -> bool:
    """Whether a page changes its records: without one nobody could fill a field
    again, so there are none."""
    return any(a.code == "change" for a in resource.kind.declared.spec.actions)


def own_fields(ctx: ListContext, resource: Any) -> tuple[OwnField, ...]:
    """The fields of ``resource`` (a ``doctype_resource.Resource``)."""
    road = own_fields_road()
    if road is None or resource is None or not takes_own_fields(resource.model):
        return ()
    if not changeable(resource):
        return ()
    return tuple(road.fields(ctx, resource.code))


def with_own_fields(ctx: ListContext, data: Dataset) -> Dataset:
    """``data`` with the organisation's own fields as columns and filters."""
    reader: Any = data.reader
    resource = getattr(reader, "resource", None)
    if not isinstance(reader, _QueryReader) or resource is None:
        return data
    if resource.code != data.code:
        return data
    held = getattr(ctx.db, "info", {})
    memo = held.setdefault("own_fields_data", {})
    key = (ctx.db.get_transaction(), ctx.tenant_id, data.code)
    if key not in memo:
        memo[key] = _declare(ctx, data, reader, resource)
    return memo[key]


def _declare(ctx: ListContext, data: Dataset, reader: Any, resource: Any) -> Dataset:
    listed = [f for f in own_fields(ctx, resource) if not f.private]
    road = own_fields_road()
    if road is None or not listed:
        return data
    said = dict(reader.declared_with)
    primary = _selectable(said["model"])
    fields, filters, joins = (list(said[k]) for k in ("fields", "filters", "joins"))
    for own in listed:
        more, expression, group = road.source(ctx, own, primary)
        joins.extend(more)
        if group is not None and own.groups:
            name = f"{own.name}__of"
            fields.append(
                field(
                    name,
                    group,
                    own.group,
                    ColumnType.CHOICE,
                    choices=tuple(
                        (
                            value,
                            LocalizedText(f"own.value.v{value.replace('-', '')}", w),
                        )
                        for value, w in own.groups
                    ),
                    private=False,
                    uses=Use.LIST | Use.FILTER | Use.FILE,
                )
            )
            filters.append(equals(name))
        choices: tuple[tuple[str, LocalizedText], ...] = ()
        if own.kind == "choice":
            choices = tuple(
                (value, LocalizedText(f"own.value.v{value.replace('-', '')}", name))
                for value, name, _ in own.choices
            )
        elif own.kind == "yes_no":
            choices = (
                ("true", LocalizedText("own.value.yes", "Yes")),
                ("false", LocalizedText("own.value.no", "No")),
            )
        type_ = TYPES[own.kind]
        if type_ is ColumnType.CHOICE and not choices:
            type_ = ColumnType.TEXT
        fields.append(
            field(
                own.name,
                expression,
                own.label,
                type_,
                choices=choices,
                private=False,
                uses=Use.LIST | Use.FILTER | Use.FILE,
            )
        )
        filters.append(equals(own.name))
    said.update(
        fields=tuple(fields),
        filters=tuple(filters),
        joins=tuple(joins),
        made=frozenset(name for f in listed for name in (f.name, f"{f.name}__of")),
    )
    built = query_dataset(**said)
    built_reader: Any = built.reader
    built_reader.resource = resource
    return replace(
        data,
        columns=built.columns,
        reader=built.reader,
        filters=built.filters,
        reaches=built.reaches,
    )


__all__ = [
    "OWN_BLOCK",
    "TYPES",
    "OwnField",
    "OwnFieldsRoad",
    "changeable",
    "install_own_fields",
    "own_fields",
    "own_fields_road",
    "set_money_rows",
    "takes_own_fields",
    "with_own_fields",
]
