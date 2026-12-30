"""One question for every road that could tell that a private record
(``kind(..., never_out=...)``) exists: may this viewer know this record?

The record's own rule for staff answers. The files list, the messages list and
the removal preview ask it here. What the viewer may not know is not shown, not
counted and not called hidden. Where nothing can answer, the answer is no."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any
from uuid import UUID

import sqlalchemy as sa

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import STAFF, Viewer

#: ``(tenant_id) -> select(file_id, record_type, record_id)``: files a module
#: keeps for a record without a file link.
Keeper = Callable[[UUID], "sa.Select[Any]"]

_KEEPERS: dict[str, Keeper] = {}


def keeps_files(code: str, said: Keeper) -> None:
    """Said at import by a module that keeps files for records without a link."""
    _KEEPERS[code] = said


def private_kinds() -> list[tuple[Any, sa.Table]]:
    from dotmac_kernel.doctype import kinds_by_table

    return [
        (kind, model.__table__)  # type: ignore[attr-defined]
        for kind, model in kinds_by_table().values()
        if kind.never_out
    ]


def private_rights() -> frozenset[str]:
    """The rights "may this viewer know this record?" asks of the data listing
    each private kind: what a page that asks it has to look up, or it answers
    "no" to everybody (D-1457). Nobody is given one."""
    from dotmac_kernel.dataset_query import _listing

    wanted: set[str | None] = set()
    for kind, _ in private_kinds():
        listed = _listing(kind.code)
        for data in () if listed is None else listed[1]:
            named = (c.permission for c in data.columns if c.name in data.named_by)
            wanted.update((data.permission, data.sees_all, *named))
    return frozenset(right for right in wanted if right)


def names(kind: Any, table: sa.Table) -> set[str]:
    """Every word a row names such a record by: the code of its data (what files
    links and notices say), the kind's, the table's and the history words."""
    from dotmac_kernel.doctype_resource import _data_code
    from dotmac_kernel.history_rights import _aliases

    return {_data_code(kind), kind.code, table.fullname} | _aliases(kind.code)


def _known(
    column: Any, code: str, tenant_id: UUID, viewer: Viewer
) -> sa.ColumnElement[bool]:
    """``column`` holds the id of a record of ``code`` this viewer may know."""
    from dotmac_kernel.dataset_query import QueryRefused, _ids_seen

    try:
        found = _ids_seen(code, TenantScope(tenant_id), replace(viewer, audience=STAFF))
    except QueryRefused:
        found = None
    if not found:
        return sa.false()
    return sa.and_(*(column.in_(ids) for ids in found))


def of_unknown(
    tenant_id: UUID, viewer: Viewer, record_type: Any, record_id: Any
) -> sa.ColumnElement[bool]:
    """The row (type, id) names a private record this viewer may not know."""
    return sa.or_(
        sa.false(),
        *(
            sa.and_(
                record_type.in_(sorted(names(kind, table))),
                ~_known(record_id, kind.code, tenant_id, viewer),
            )
            for kind, table in private_kinds()
        ),
    )


def file_known(
    tenant_id: UUID, viewer: Viewer, file_id: Any, links: Keeper
) -> sa.ColumnElement[bool]:
    """No record that holds or keeps this file is one the viewer may not know.
    One such record is enough, whatever else holds the file. ``links`` are the
    files module's own."""
    if not private_kinds():
        return sa.true()
    found = []
    for said in (links, *(_KEEPERS[code] for code in sorted(_KEEPERS))):
        held = said(tenant_id).subquery()
        found.append(
            ~sa.exists(
                sa.select(held.c.file_id).where(
                    held.c.file_id == file_id,
                    of_unknown(tenant_id, viewer, held.c.record_type, held.c.record_id),
                )
            )
        )
    return sa.and_(*found)


def named_in(
    words: Any, code: str, tenant_id: UUID, viewer: Viewer
) -> sa.ColumnElement[bool]:
    """``words`` hold the id of a record of ``code`` this viewer may know. For
    a row that names its record only inside a key."""
    from dotmac_kernel.history_rights import _plain

    for kind, table in private_kinds():
        if kind.code != code:
            continue
        return sa.exists(
            sa.select(table.c.id).where(
                table.c.tenant_id == tenant_id,
                _known(table.c.id, code, tenant_id, viewer),
                _plain(words).contains(_plain(sa.cast(table.c.id, sa.String))),
            )
        )
    return sa.false()


def unknown_among(
    db: Any,
    tenant_id: UUID,
    viewer: Viewer | None,
    code: str,
    table: sa.Table,
    where: list[Any],
) -> bool:
    """Whether a row of the private kind's table that meets ``where`` is one the
    viewer may not know. Nobody named: every one is."""
    query = sa.select(table.c.id).where(*where)
    if viewer is not None:
        query = query.where(~_known(table.c.id, code, tenant_id, viewer))
    return db.execute(query.limit(1)).first() is not None


__all__ = [
    "Keeper",
    "file_known",
    "keeps_files",
    "named_in",
    "names",
    "of_unknown",
    "private_kinds",
    "private_rights",
    "unknown_among",
]
