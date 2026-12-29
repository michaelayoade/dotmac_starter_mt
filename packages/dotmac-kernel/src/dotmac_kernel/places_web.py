"""The screens of Place and Region, both drawn from their definitions.

Stateless: the tables are the kernel's. Place is the official list, filled by
import; Region is the company's own, and two can be joined. Whatever points at
a region moves to the one that stays."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import func, select

from dotmac_kernel import places, regions
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.lists import ActionField, ListContext, Worked
from dotmac_kernel.models import Base
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.record_kind import action
from dotmac_kernel.taken_back import switched_off
from dotmac_kernel.web_surfaces import LocalizedText

__all__ = ["places_modules"]

_INTO = LocalizedText("region.join.into", "Join into")
_WARNS = LocalizedText(
    "region.join.confirm",
    "Everything in this region moves to the other one, and this one goes out of use.",
)
_SAME = LocalizedText("region.join.same", "Choose another region.")
_INSIDE = LocalizedText(
    "region.join.inside", "Choose a region that isn't part of this one."
)
_OUT = LocalizedText("region.join.out", "That region is out of use.")
_REGION = LocalizedText("place.region", "Region, empty for none")
_GONE = LocalizedText("place.set_region.out", "That region is out of use.")
_SET_WARNS = LocalizedText(
    "place.set_region.confirm",
    "Each place chosen gets this region, replacing the one it had.",
)


def set_region(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    """Also over ticked places: how a region is filled in for many at once."""
    place = ctx.db.scalar(
        select(places.Place)
        .where(
            places.Place.tenant_id == ctx.tenant_id,
            places.Place.id == UUID(str(record_id)),
        )
        .with_for_update()
    )
    if place is None:
        raise NotFoundError("The record is not there.")
    into = values.get("region")
    if into:
        region = _region(ctx, UUID(str(into)))
        if region is None or not region.active:
            raise ConflictError(_GONE.default, code="blocked")
    place.region_id = UUID(str(into)) if into else None
    ctx.db.flush()


def _references() -> Iterator[tuple[type, sa.Column[Any]]]:
    """Every mapped column that names a region, whichever module's it is."""
    mapped = {m.local_table: m.class_ for m in Base.registry.mappers}
    for table in Base.metadata.sorted_tables:
        for key in table.foreign_keys:
            if key.target_fullname.removeprefix("public.") != "regions.id":
                continue
            held = mapped.get(table)
            if held is None:  # nothing to record the change through
                raise ConflictError(
                    f"{table.name} names regions and cannot be moved here.",
                    code="blocked",
                )
            yield held, key.parent


def _region(ctx: ListContext, region_id: UUID, *, lock: bool = False) -> Any:
    query = select(regions.Region).where(
        regions.Region.tenant_id == ctx.tenant_id, regions.Region.id == region_id
    )
    return ctx.db.scalar(query.with_for_update() if lock else query)


def _named(model: type) -> str:
    kind = getattr(model, "__kind__", None)
    table = str(model.__tablename__)  # type: ignore[attr-defined]
    return str(kind.plural) if kind else table.replace("_", " ").capitalize()


def would_move(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    """How many records of each sort name this region. Reads only."""
    old = UUID(record_id)
    rows = []
    for model, column in _references():
        found = ctx.db.scalar(
            select(func.count())
            .select_from(model)
            .where(
                model.tenant_id == ctx.tenant_id,  # type: ignore[attr-defined]
                column == old,
            )
        )
        if found:
            what = _named(model)
            if model is regions.Region:
                what = "Regions that are part of it"
            rows.append((what, str(found)))
    return Worked(columns=("What moves", "Records"), rows=tuple(rows))


def _inside(ctx: ListContext, candidate: Any, old: UUID) -> bool:
    seen: set[UUID] = set()
    while candidate.parent is not None and candidate.parent not in seen:
        if candidate.parent == old:
            return True
        seen.add(candidate.parent)
        candidate = _region(ctx, candidate.parent)
    return False


def _already(ctx: ListContext, model: type, row: Any, name: str, into: UUID) -> bool:
    """Whether a link like this one is there for the region that stays."""
    table: sa.Table = model.__table__  # type: ignore[attr-defined]
    keys = [list(table.primary_key.columns)]
    keys += [
        list(c.columns) for c in table.constraints if isinstance(c, sa.UniqueConstraint)
    ]
    for columns in keys:
        names = [c.key for c in columns]
        if name not in names or names == [name]:
            continue
        where = [
            table.c[other] == (into if other == name else getattr(row, other))
            for other in names
        ]
        if ctx.db.scalar(select(func.count()).select_from(table).where(*where)):
            return True
    return False


def join_region(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    old, into = UUID(str(record_id)), UUID(str(values["into"]))
    if old == into:
        raise ConflictError(_SAME.default, code="blocked")
    # one order for two joins of the same pair
    held = {key: _region(ctx, key, lock=True) for key in sorted((old, into))}
    source, target = held[old], held[into]
    if source is None or target is None or not target.active:
        raise ConflictError(_OUT.default, code="blocked")
    if _inside(ctx, target, old):
        raise ConflictError(_INSIDE.default, code="blocked")
    confirm_worked()
    for model, column in _references():
        rows = ctx.db.scalars(
            select(model).where(
                model.tenant_id == ctx.tenant_id,  # type: ignore[attr-defined]
                column == old,
            )
        ).all()
        for row in rows:
            # a link both regions hold is kept once
            if _already(ctx, model, row, column.key, into):
                ctx.db.delete(row)
            else:
                setattr(row, column.key, into)
        ctx.db.flush()
    source.active = False
    ctx.db.flush()


def places_modules() -> tuple[ModuleManifest, ModuleManifest]:
    """One module for each: a module's data is named under its own code."""
    official = module_manifest(
        resource(
            places.Place,
            taken_back=switched_off(
                "Change or switch off a place on its own page, or set what replaced it."
            ),
            refusals=(_GONE,),
            actions=(
                action(
                    "set_region",
                    LocalizedText("place.set_region", "Set region"),
                    regions.Region.__kind__.change,
                    set_region,
                    ask=(
                        ActionField(
                            "region", _REGION, kind="record", record="region.region"
                        ),
                    ),
                    bulk=True,
                    confirm=_SET_WARNS,
                ),
            ),
        ),
        code="place",
        version="0.1.0",
    )
    own = module_manifest(
        resource(
            regions.Region,
            refusals=(_SAME, _INSIDE, _OUT),
            actions=(
                action(
                    "join",
                    LocalizedText("region.join", "Join into another region"),
                    regions.Region.__kind__.change,
                    join_region,
                    ask=(
                        ActionField(
                            "into",
                            _INTO,
                            kind="record",
                            record="region.region",
                            required=True,
                        ),
                    ),
                    confirm=_WARNS,
                    applies_to=lambda row: bool(row.get("active")),
                    works_out=would_move,
                ),
            ),
        ),
        code="region",
        version="0.1.0",
    )
    return official, own
