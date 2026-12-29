"""Saved column layouts: how one kind of file is laid out.

A person who may import makes one by name for a kind: which column feeds which
field, how dates and numbers are written, and how many rows stand above the
headings. A file with one signed amount maps that field; one with money in and
out in two columns maps both. The next import offers them, beside the examples
modules declare (`kinds.LAYOUTS_POINT`). No layout holds anything of a file.
"""

from __future__ import annotations

import enum
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    choice,
    day,
    kind,
    link,
    none,
    removed_only,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.field_values import DATE_ORDERS, DECIMAL_SIGNS
from dotmac_kernel.list_action import ActionRefused
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.namespaces import module_schema
from dotmac_kernel.retiring import retiring
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session

from dotmac_imports.contracts import ColumnMapping, FieldSet, normalize_column
from dotmac_imports.kinds import LAYOUTS_POINT, ImportKind, LayoutExample, all_kinds

SCHEMA: Final = module_schema("imports")
_SHOWN: Final = Use.LIST | Use.FORM | Use.FILE
_EXAMPLE: Final = "example:"


class DateOrder(enum.StrEnum):
    ISO = DATE_ORDERS[0]
    DMY = DATE_ORDERS[1]
    MDY = DATE_ORDERS[2]


class DecimalSign(enum.StrEnum):
    POINT = DECIMAL_SIGNS[0]
    COMMA = DECIMAL_SIGNS[1]


class ImportLayout(Record):
    __tablename__ = "import_layouts"
    __kind__ = kind(
        "import_layout",
        "Column layout",
        read="imports.layout.read",
        change="imports.layout.change",
        lifecycle=none("a saved shape of a file, retired or brought back"),
        sees=EVERYONE_WITH_THE_RIGHT,
        ends="retired_on",
        no_import="made on its page",
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "import_kind", "name", name="uq_import_layouts_name"
        ),
        {"schema": SCHEMA},
    )

    name: Mapped[str] = text("Name", 120, uses=_SHOWN | Use.SEARCH)
    #: Chosen when the layout is made and never changed.
    import_kind: Mapped[str] = text("Import", 60, uses=Use.LIST | Use.FILTER)
    date_order: Mapped[DateOrder] = choice(
        "Dates", DateOrder, default=DateOrder.ISO, uses=_SHOWN
    )
    decimal_sign: Mapped[DecimalSign] = choice(
        "Numbers", DecimalSign, default=DecimalSign.POINT, uses=_SHOWN
    )
    skip_rows: Mapped[int] = whole(
        "Rows to skip above the headings", minimum=0, uses=_SHOWN
    )
    #: A retired layout is not offered for a next file.
    retired_on: Mapped[date | None] = day("Retired on", uses=Use.LIST | Use.FILTER)


class ImportLayoutColumn(Record):
    __tablename__ = "import_layout_columns"
    __kind__ = kind(
        "import_layout_column",
        "Layout column",
        read="imports.layout.read",
        change="imports.layout.change",
        lifecycle=none("moves with its layout"),
        sees=THROUGH_PARENT,
        parent="layout",
        numbered=True,
        title="line",
        ends=removed_only("when its layout is changed"),
    )
    __table_args__ = ({"schema": SCHEMA},)

    layout: Mapped[UUID] = link("import_layout", "Layout", uses=_SHOWN)
    line: Mapped[int] = whole("Line", uses=Use.LIST)
    #: The field's name, or the heading the kind's template gives it.
    field: Mapped[str] = text("Field", 120, uses=_SHOWN)
    heading: Mapped[str] = text("Column in the file", 200, uses=_SHOWN)


def _importable(ctx: ListContext) -> tuple[ImportKind, ...]:
    return tuple(
        item
        for item in all_kinds()
        if all(ctx.can(right) for right in (item.permission, *item.also))
    )


def _kinds_offered(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    return tuple((item.code, item.name) for item in _importable(ctx))


_NOT_YOURS: Final = LocalizedText(
    "imports.layout.not_yours", "Choose an import you may make"
)


def _new_layout(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    # a layout is made only by who may import that kind
    wanted = str(values.get("of_kind") or "")
    if wanted not in {item.code for item in _importable(ctx)}:
        raise ActionRefused(_NOT_YOURS)
    ctx.db.add(
        ImportLayout(
            id=record_id,
            tenant_id=ctx.tenant_id,
            import_kind=wanted,
            name=str(values.get("name") or "").strip(),
            date_order=DateOrder(str(values.get("date_order") or "iso")),
            decimal_sign=DecimalSign(str(values.get("decimal_sign") or "point")),
            skip_rows=int(values.get("skip_rows") or 0),
        )
    )
    ctx.db.flush()
    return record_id


LAYOUT: Final = resource(
    ImportLayout,
    create=_new_layout,
    ask=(
        ActionField(
            "of_kind",
            LocalizedText("imports.layout.of_kind", "Import"),
            "select",
            required=True,
            options=_kinds_offered,
        ),
    ),
    refusals=(_NOT_YOURS,),
    lines=(resource(ImportLayoutColumn),),
    actions=retiring(ImportLayout),
)


# -- using one ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Layout:
    """A saved layout or a declared example, ready to read a file with."""

    key: str
    name: str
    columns: tuple[tuple[str, str], ...]
    date_order: str
    decimal_sign: str
    skip_rows: int


class LayoutRefused(Exception):
    """In words for the person; names what the layout says, never a cell."""


def layouts_of(db: Session, tenant_id: UUID, kind_code: str) -> tuple[Layout, ...]:
    """The kind's layouts: the organisation's own, then the declared examples."""
    saved = db.scalars(
        select(ImportLayout)
        .where(
            ImportLayout.tenant_id == tenant_id,
            ImportLayout.import_kind == kind_code,
            ImportLayout.retired_on.is_(None),
        )
        .order_by(ImportLayout.name)
    ).all()
    out = []
    for row in saved:
        columns = db.execute(
            select(ImportLayoutColumn.field, ImportLayoutColumn.heading)
            .where(
                ImportLayoutColumn.tenant_id == tenant_id,
                ImportLayoutColumn.layout == row.id,
            )
            .order_by(ImportLayoutColumn.line)
        ).all()
        out.append(
            Layout(
                str(row.id),
                row.name,
                tuple((field, heading) for field, heading in columns),
                str(row.date_order),
                str(row.decimal_sign),
                row.skip_rows,
            )
        )
    examples = (
        item
        for item in active_contributions(LAYOUTS_POINT)
        if isinstance(item, LayoutExample) and item.kind == kind_code
    )
    out.extend(
        Layout(
            _EXAMPLE + item.code,
            item.name,
            item.columns,
            item.date_order,
            item.decimal_sign,
            item.skip_rows,
        )
        for item in examples
    )
    return tuple(out)


def keep_layout(
    db: Session,
    tenant_id: UUID,
    kind_code: str,
    name: str,
    *,
    mapping: Sequence[tuple[str, str]],
    date_order: str,
    decimal_sign: str,
    heading_row: int,
) -> None:
    """A matching made by hand, kept under a name for the next file. A name
    that is taken is refused: a saved layout is never written over."""
    name = name.strip()
    taken = db.scalar(
        select(ImportLayout.id).where(
            ImportLayout.tenant_id == tenant_id,
            ImportLayout.import_kind == kind_code,
            ImportLayout.name == name,
        )
    )
    if taken is not None:
        raise LayoutRefused("A layout of this name is there already.")
    if len(name) > 120:
        raise LayoutRefused("The layout's name is too long.")
    layout = ImportLayout(
        id=uuid4(),
        tenant_id=tenant_id,
        import_kind=kind_code,
        name=name,
        date_order=DateOrder(date_order),
        decimal_sign=DecimalSign(decimal_sign),
        skip_rows=heading_row - 1,
    )
    db.add(layout)
    db.flush()
    for line, (target, source) in enumerate(mapping, 1):
        db.add(
            ImportLayoutColumn(
                id=uuid4(),
                tenant_id=tenant_id,
                layout=layout.id,
                line=line,
                field=target,
                heading=source,
            )
        )
    db.flush()


def mapping_of(
    layout: Layout, headings: Sequence[str], fields: FieldSet
) -> ColumnMapping:
    """The layout's columns in this file. A field or column it names that is not
    there refuses the file: nothing is matched by guess."""
    named: dict[str, str] = {}
    for item in fields.fields:
        named[normalize_column(item.heading)] = item.name
        named[normalize_column(item.name)] = item.name
    held = {normalize_column(heading): heading for heading in headings if heading}
    out: dict[str, str] = {}
    for field, heading in layout.columns:
        target = named.get(normalize_column(field))
        if target is None:
            raise LayoutRefused(f"This import has no field {field}.")
        if target in out:
            raise LayoutRefused(f"The layout fills {field} twice.")
        source = held.get(normalize_column(heading))
        if source is None:
            raise LayoutRefused(f"The file has no column {heading}.")
        out[target] = source
    return ColumnMapping.from_mapping(out)


__all__ = [
    "LAYOUT",
    "DateOrder",
    "DecimalSign",
    "ImportLayout",
    "ImportLayoutColumn",
    "Layout",
    "LayoutRefused",
    "layouts_of",
    "mapping_of",
]
