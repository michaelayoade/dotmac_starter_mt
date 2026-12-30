"""A record a person names is not newly linked once it is retired, whoever
writes the link.

The form, API, import and action questions refuse it where they ask. A module's
own command writes its links itself, so this is checked once, where they are
written: a link that is new in this save and points at an id the person handed
in. A link carried forward from another record (a renewal, a copy, a reversal)
was not handed in and is left alone.

A statement over many rows (an ``insert`` or ``update`` of a mapped record run
through the session) is checked by the same answer. Not covered: a statement
run on the connection or written as text, one that copies from a select, and a
module's own route that does not go through the record roads.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import UnmappedColumnError

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, installed_datasets
from dotmac_kernel.datasets import DatasetQuery, Use, Viewer
from dotmac_kernel.doctype import kinds_by_table, retired_name
from dotmac_kernel.exceptions import BadRequestError

_KEY = "dotmac_chosen"


def _collect(value: Any, found: set[UUID]) -> None:
    if isinstance(value, UUID):
        found.add(value)
    elif isinstance(value, str):
        if 32 <= len(value) <= 36:
            try:
                found.add(UUID(value))
            except ValueError:
                pass
    elif isinstance(value, Mapping):
        for one in value.values():
            _collect(one, found)
    elif isinstance(value, list | tuple | set | frozenset):
        for one in value:
            _collect(one, found)


@contextmanager
def chosen_by_person(ctx: Any, values: Any) -> Iterator[None]:
    """While a module's own code acts on ``values``: what it links anew among
    the ids in them must not be retired. Flushes before it ends."""
    found: set[UUID] = set()
    _collect(values, found)
    if not found:
        yield
        return
    info = ctx.db.info
    before = info.get(_KEY)
    held = found | (before[2] if before else set())
    info[_KEY] = (ctx.tenant_id, ctx.now, held, ctx)
    try:
        yield
        ctx.db.flush()
    finally:
        if before is None:
            info.pop(_KEY, None)
        else:
            info[_KEY] = before


@event.listens_for(Session, "before_flush")
def _refuse_retired(session: Session, context: Any, instances: Any) -> None:
    held = session.info.get(_KEY)
    if held is None:
        return
    tenant_id, now, chosen, ctx = held
    for row in [*session.new, *session.dirty]:
        state: Any = sa.inspect(row)
        for column in state.mapper.local_table.columns:
            if not column.foreign_keys:
                continue
            try:
                name = state.mapper.get_property_by_column(column).key
            except UnmappedColumnError:
                continue
            added = state.attrs[name].history.added
            if not added or added[0] is None:
                continue
            linked: set[UUID] = set()
            _collect(added[0], linked)
            if not linked & chosen:
                continue
            for key in column.foreign_keys:
                if key.column.name != "id":
                    continue
                with session.no_autoflush:
                    retired = retired_name(
                        session, tenant_id, key.column.table, added[0], now
                    )
                if retired is not None:
                    said = retired_said(ctx, key.column.table, added[0], retired)
                    raise BadRequestError(f"{said} is retired.")


def retired_said(ctx: Any, table: sa.Table, record_id: Any, title: str) -> str:
    """What a refusal calls a retired record. ``title`` is its stored title;
    where its data names it by a computed column (``named_as=``), that column
    as the asking person reads it, and the kind's name alone to who may not."""
    # the list's module reads the record roads, which read this one
    from dotmac_kernel.list_of import _may_choose

    try:
        datasets = installed_datasets()
    except ContributionError:
        return title
    data = next((d for d in datasets if d.shown_as and d.table == table.fullname), None)
    if data is None:
        return title
    try:
        viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
        reader: Any = data.reader
        key = str(data.key)
        page = None
        if _may_choose(ctx, data):
            asked = DatasetQuery(
                viewer,
                (key, data.shown_as),
                {},
                None,
                1,
                ids=(str(record_id),),
                road=Use.LIST,
            )
            page = reader.page(ctx.db, TenantScope(ctx.tenant_id), asked)
    except (ValueError, TypeError):  # refused (QueryRefused), or a job's press
        page = None
    if page is None or not page.rows:
        found = kinds_by_table().get(table.fullname)
        return "That record" if found is None else f"That {found[0].name.lower()}"
    return str(page.rows[0][data.shown_as])


def _given(statement: Any, parameters: Any) -> Iterator[tuple[str, Any]]:
    """``(column, value)`` of what an insert or update writes, as far as it is
    given outright: in ``values(...)`` or in the rows handed with it."""
    single = getattr(statement, "_values", None) or {}
    many = getattr(statement, "_multi_values", None) or ()
    for held in (single, *(row for rows in many for row in rows)):
        if isinstance(held, Mapping):
            for key, value in held.items():
                yield getattr(key, "key", key), getattr(value, "value", value)
    for row in parameters if isinstance(parameters, list) else [parameters]:
        if isinstance(row, Mapping):
            yield from row.items()


@event.listens_for(Session, "do_orm_execute")
def _refuse_retired_many(state: Any) -> None:
    held = state.session.info.get(_KEY)
    if held is None or not (state.is_insert or state.is_update):
        return
    tenant_id, now, chosen, ctx = held
    table = getattr(state.statement, "table", None)
    if table is None:
        return
    for name, value in list(_given(state.statement, state.parameters)):
        column = table.columns.get(name) if isinstance(name, str) else None
        if column is None or not column.foreign_keys or value is None:
            continue
        linked: set[UUID] = set()
        _collect(value, linked)
        if not linked & chosen:
            continue
        for key in column.foreign_keys:
            if key.column.name != "id":
                continue
            with state.session.no_autoflush:
                retired = retired_name(
                    state.session, tenant_id, key.column.table, value, now
                )
            if retired is not None:
                said = retired_said(ctx, key.column.table, value, retired)
                raise BadRequestError(f"{said} is retired.")
