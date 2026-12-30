"""Which rows point at a record: asked before one is removed."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session


def scoped(table: sa.Table, tenant_id: uuid.UUID | None) -> list[Any]:
    if tenant_id is None or "tenant_id" not in table.c:
        return []
    return [table.c.tenant_id == tenant_id]


def _own(table: sa.Table) -> Any:
    """The column that names one row: ``id``, or a one-to-one part's link."""
    if "id" in table.c:
        return table.c.id
    keys = [c for c in table.primary_key.columns if c.name != "tenant_id"]
    return keys[0] if len(keys) == 1 else None


def used_by(
    db: Session,
    tenant_id: uuid.UUID | None,
    going: Mapping[sa.Table, Sequence[uuid.UUID]],
) -> set[str]:
    """Tables with a row that points at one of these and is not going too.

    A one-to-one part (its key is the link) goes with its record, so what points
    at the part is asked about too, and a part that is never removed refuses.
    """
    from dotmac_kernel.write_rules import kept_because

    leaving = {table: list(ids) for table, ids in going.items()}
    waiting = list(leaving)
    tables = next(iter(leaving)).metadata.tables
    used: set[str] = set()
    while waiting:
        referred = waiting.pop(0)
        ids = leaving[referred]
        for other in tables.values():
            for key in other.foreign_key_constraints:
                if key.referred_table is not referred:
                    continue
                column = next(
                    (e.parent for e in key.elements if e.column is _own(referred)),
                    None,
                )
                if column is None or not sa.inspect(db.connection()).has_table(
                    other.name, schema=other.schema
                ):
                    continue
                query = sa.select(column).where(
                    column.in_(ids), *scoped(other, tenant_id)
                )
                if set(other.primary_key.columns) == {column}:
                    parts = list(db.execute(query).scalars())
                    if parts and kept_because(other):
                        used.add(_word(other))
                    elif parts and other not in leaving:
                        leaving[other] = parts
                        waiting.append(other)
                    continue
                if other in leaving:
                    query = query.where(_own(other).not_in(leaving[other]))
                if db.execute(query.limit(1)).first() is not None:
                    used.add(_word(other))
    return used


#: What `used_by` calls records that never go outward.
OTHER_RECORDS = "other records"
#: The one sentence of a removal refused because something points at the record,
#: whatever it is: a sentence only a private record could make would tell of it.
STILL_USED = "Other records still use this one."


def still_used(named: Sequence[str]) -> str:
    """``STILL_USED``, naming what this viewer may be told of."""
    if not named:
        return STILL_USED
    return f"{STILL_USED[:-1]}: {', '.join(named)}."


def _word(table: sa.Table) -> str:
    """The table's name, but never that of records that never go outward: the
    name alone would say there is one."""
    from dotmac_kernel.doctype import kind_of

    kind = kind_of(table)
    return OTHER_RECORDS if kind is not None and kind.never_out else table.name
