"""Where a strand goes: from one end, through splices and splitters, to the
other. Read from what was recorded; where the record stops, so does the trace."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_fiber_plant.models import (
    Splice,
    SplitterPort,
    Strand,
    Structure,
    Termination,
)

_FAR: Final = 200


@dataclass(frozen=True, slots=True)
class End:
    id: str
    strand: str
    place: str
    name: str
    port: str | None


@dataclass(frozen=True, slots=True)
class Join:
    one: str
    other: str
    place: str
    loss: Decimal | None


@dataclass(frozen=True, slots=True)
class Found:
    lines: tuple[str, ...]
    complete: bool
    loss: Decimal | None


def walk(
    start: str,
    ends: Sequence[End],
    joins: Sequence[Join],
    #: port -> (splitter, side)
    ports: Mapping[str, tuple[str, str]],
    strands: Mapping[str, str],
    places: Mapping[str, str],
) -> Found:
    by_id = {end.id: end for end in ends}
    at = by_id[start]
    strand, came_in = at.strand, at.id
    lines = [f"{at.name} at {places.get(at.place, '?')}", strands.get(strand, "?")]
    seen, used, losses = {strand}, set(), []

    def done(line: str, complete: bool) -> Found:
        return Found((*lines, line), complete, sum(losses, Decimal()) or None)

    while len(seen) <= _FAR:
        here = [
            (number, join)
            for number, join in enumerate(joins)
            if number not in used and strand in (join.one, join.other)
        ]
        if len(here) > 1:
            return done("joined twice from here: which way can't be told", False)
        if here:
            number, join = here[0]
            used.add(number)
            strand = join.other if join.one == strand else join.one
            came_in = ""
            if join.loss is not None:
                losses.append(join.loss)
            lines.append(f"joined at {places.get(join.place, '?')}")
        else:
            far = [e for e in ends if e.strand == strand and e.id != came_in]
            if len(far) != 1:
                return done("the record stops here", False)
            end = far[0]
            side = ports.get(end.port or "")
            if side is None:
                return done(f"{end.name} at {places.get(end.place, '?')}", True)
            splitter, role = side
            if role != "output":
                return done("into a splitter, which goes several ways", False)
            inputs = [e for e in ends if ports.get(e.port or "") == (splitter, "input")]
            if len(inputs) != 1:
                return done("the splitter's input is not recorded", False)
            strand, came_in = inputs[0].strand, inputs[0].id
            lines.append(f"through the splitter at {places.get(splitter, '?')}")
        if strand in seen:
            return done("the joins go round in a circle", False)
        seen.add(strand)
        lines.append(strands.get(strand, "?"))
    return done("too long to follow", False)


def traced(db: Session, tenant_id: UUID, end_id: UUID) -> Found:
    def rows(model: type) -> Sequence[object]:
        return db.scalars(select(model).where(model.tenant_id == tenant_id)).all()

    ends = [
        End(
            str(row.id),
            str(row.strand_id),
            str(row.structure_id),
            row.endpoint_ref,
            row.port_ref,
        )
        for row in rows(Termination)
    ]
    joins = [
        Join(
            str(row.left_strand_id),
            str(row.right_strand_id),
            str(row.structure_id),
            row.loss_db,
        )
        for row in rows(Splice)
    ]
    ports = {
        str(row.id): (str(row.structure_id), row.role) for row in rows(SplitterPort)
    }
    return walk(
        str(end_id),
        ends,
        joins,
        ports,
        {str(row.id): row.label for row in rows(Strand)},
        {str(row.id): row.name for row in rows(Structure)},
    )
