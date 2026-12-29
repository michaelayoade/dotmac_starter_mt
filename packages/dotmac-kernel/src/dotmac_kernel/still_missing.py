"""The one list of what records still lack, from the definitions' needs.

A record stands on it when a need that holds for it as it is isn't met, or when
a job could not take a step for it. It is worked out when asked, so a filled
field takes the record off at once. A reader sees only kinds they may read,
records their lists show them, and no field their rights hide.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import object_session

from dotmac_kernel import record_actions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.conditions import text_of
from dotmac_kernel.dataset_query import _ids_seen
from dotmac_kernel.datasets import STAFF, Viewer
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import Kind, field_of, kinds_by_table, restricted_columns
from dotmac_kernel.models import MissingNote
from dotmac_kernel.module_choice import switched_off
from dotmac_kernel.needs import (
    FILE,
    WENT_ON,
    Missing,
    Must,
    _judge,
    company_needs,
    file_fields,
    held_in,
    missing,
    missing_elsewhere,
    needs_of,
)
from dotmac_kernel.page_addresses import page_of

#: Records of one kind looked at, at most; past it the list says there is more.
SCAN: Final = 1000


@dataclass(frozen=True, slots=True)
class Lack:
    """What one record lacks, for one step or as it stands."""

    kind: str
    label: str
    record_id: UUID
    title: str
    page: str
    #: The step a job could not take; empty: the record as it is.
    step: str
    what: str
    who_can: str
    #: This reader may change records of the kind.
    changes: bool


def _candidates(
    table: Any, declared: Kind, needs: Sequence[Must], noted: set[UUID]
) -> Any:
    """The rows that may lack something: a narrowing only, judged afterwards."""
    ways = [table.c.id.in_(noted)] if noted else []
    life = declared.lifecycle
    for need in needs:
        parts = []
        if need.at:
            if not (held := held_in(life, need)):
                continue  # asked at a step only
            parts.append(table.c[life.column].in_(sorted(held)))
        if not need.counts and all(name in table.c for name in need.names):
            empty = [_empty(table.c[name]) for name in need.names]
            if need.pair:  # one is empty, not all of them
                parts += [sa.or_(*empty), sa.not_(sa.and_(*empty))]
            else:
                parts += empty
        ways.append(sa.and_(sa.true(), *parts))
    return sa.or_(*ways) if ways else None


def _empty(column: Any) -> Any:
    if isinstance(column.type, sa.String) and not isinstance(column.type, sa.Enum):
        return sa.or_(column.is_(None), sa.func.trim(column) == "")
    return column.is_(None)


def _over(declared: Kind, row: Any) -> bool:
    """The record was ended by the field its kind says ends it."""
    ends = declared.ends
    if not isinstance(ends, str) or ends not in row.__table__.c:
        return False
    held = getattr(row, ends)
    if isinstance(held, bool):
        return not held
    # an end date still ahead has not ended it
    day = held
    if isinstance(held, datetime):
        day = company_day(object_session(row), row.tenant_id, held)
    return day is not None and day <= company_day(
        object_session(row), row.tenant_id, datetime.now(UTC)
    )


def _fillable(declared: Kind, names: Sequence[str], status: str) -> bool:
    """Whether somebody can still give what is missing: a record that is closed
    is not on a list nobody could clear."""
    life = declared.lifecycle
    if (
        not life.actions
        or status == life.start
        or status in (*life.running, *life.left_otherwise)
    ):
        return True
    # closed is a status no step leaves; from any other the record goes on
    if any(
        status in step.from_states and step.to and step.to != status
        for step in declared.record_actions
    ):
        return True
    for name in names:
        if name.startswith("lines:"):
            if life.lines_open(name.rpartition(".")[2].rpartition(":")[2], status):
                return True
        elif life.is_open(name, status):
            return True
    return any(
        status in step.from_states
        and set(names) & {*step.own_sets, *(asked for asked, _ in step.ask)}
        for step in declared.record_actions
    )


def _clearable(declared: Kind, row: Any, said: Sequence[Missing]) -> list[Missing]:
    """What of this can still be filled in. A linked record's lack stays: it is
    that record's to fill."""
    if _over(declared, row):
        return []
    life = declared.lifecycle
    status = text_of(getattr(row, life.column)) if life.actions else ""
    return [one for one in said if one.record or _fillable(declared, one.names, status)]


def _shown(model: type, one: Missing, holds: Callable[[str], bool]) -> tuple[str, ...]:
    """The labels this reader may be told: not those of a field kept from them."""
    if not one.names:  # all of it is kept from them, and says so
        return one.labels
    table: Any = model.__table__  # type: ignore[attr-defined]
    kept = restricted_columns(table)
    out = []
    for name, label in zip(one.names, one.labels, strict=False):
        said = field_of(table.c[name]) if name in table.c else None
        if not (name in kept and said is not None and not holds(said.right)):
            out.append(label)
    return tuple(out)


def _reader(
    db: Any, tenant_id: UUID, actor_id: str, holds: Callable[[str], bool]
) -> Any:
    return SimpleNamespace(
        db=db, tenant_id=tenant_id, actor_id=actor_id, audience=STAFF, can=holds
    )


def _sees(reader: Any, declared: Kind, table: Any, record_id: UUID) -> bool:
    """Whether the reader's own lists show that record."""
    viewer = Viewer(UUID(reader.actor_id), reader.can, STAFF, db=reader.db)
    seen = _ids_seen(declared.code, TenantScope(reader.tenant_id), viewer)
    if not seen:
        return False
    query = sa.select(table.c.id).where(
        table.c.id == record_id, *(table.c.id.in_(ids) for ids in seen)
    )
    return reader.db.execute(query).first() is not None


def _told(reader: Any, model: type, said: Sequence[Missing]) -> tuple[str, str]:
    """``(what, who)`` as this reader may be told it; empty where nothing is. A
    linked record's lack: the same questions as for the record itself."""
    kinds = {d.code: (d, m) for d, m in kinds_by_table().values()}
    what, who = [], set()
    for one in said:
        of = model
        if one.record:
            if one.record_kind not in kinds or one.record_id is None:
                continue
            declared, of = kinds[one.record_kind]
            table: Any = of.__table__  # type: ignore[attr-defined]
            if not reader.can(declared.read) or not _sees(
                reader, declared, table, one.record_id
            ):
                continue
        if not (shown := _shown(of, one, reader.can)):
            continue
        what.append((f"{one.record}: " if one.record else "") + " or ".join(shown))
        if one.who_can:
            who.add(one.who_can)
    return ", ".join(what), ", ".join(sorted(who))


def lacks(ctx: Any, holds: Callable[[str], bool]) -> tuple[list[Lack], list[str]]:
    """What this member of staff may see, and the kinds that were cut short."""
    if ctx.audience != STAFF:
        return [], []
    reader = _reader(ctx.db, ctx.tenant_id, ctx.actor_id, holds)
    viewer = Viewer(UUID(ctx.actor_id), holds, ctx.audience, db=ctx.db)
    company = company_needs(ctx)
    found: list[Lack] = []
    cut: list[str] = []
    #: kind -> record -> the steps a job could not take
    waiting: dict[str, dict[UUID, list[str]]] = {}
    for kind_code, record_id, step in ctx.db.execute(
        sa.select(MissingNote.kind, MissingNote.record_id, MissingNote.step).where(
            MissingNote.tenant_id == ctx.tenant_id
        )
    ):
        waiting.setdefault(kind_code, {}).setdefault(record_id, []).append(step)
    for declared, model in list(kinds_by_table().values()):
        table: Any = model.__table__
        noted = waiting.get(declared.code, {})
        needs = [need for need, _ in needs_of(declared, company)]
        if not (needs or noted):
            continue
        if switched_off(table.schema) or not holds(declared.read):
            continue
        wanted = _candidates(table, declared, needs, set(noted))
        if wanted is None:
            continue
        seen = _ids_seen(declared.code, TenantScope(ctx.tenant_id), viewer)
        if not seen:
            continue
        rows = ctx.db.scalars(
            sa.select(model)
            .where(
                table.c.tenant_id == ctx.tenant_id,
                *(table.c.id.in_(ids) for ids in seen),
                wanted,
            )
            .order_by(table.c.id)
            .limit(SCAN + 1)
        ).all()
        if len(rows) > SCAN:
            cut.append(declared.plural or declared.name)
        steps = {a.code: a for a in declared.record_actions}
        life = declared.lifecycle
        for row in rows[:SCAN]:
            status = text_of(getattr(row, life.column)) if life.actions else ""
            asked = [("", missing(reader, model, row, standing=True, shown=True))]
            for held in sorted(noted.get(row.id, ())):
                went_on = held.startswith(WENT_ON)
                step = held.removeprefix(WENT_ON)
                action = steps.get(step)
                # a note of a step the record can no longer take says nothing,
                # unless the step went on without it
                if action is None or (
                    not went_on and life.actions and status not in action.from_states
                ):
                    continue
                said = missing(reader, model, row, step, shown=True)
                command = record_actions._WIRED.get((declared.code, step))
                if command is not None:
                    said += missing_elsewhere(
                        reader, model, row, command.name, shown=True
                    )
                asked.append((action.label, said))
            for label, said in asked:
                what, who = _told(reader, model, _clearable(declared, row, said))
                if what:
                    found.append(
                        Lack(
                            declared.code,
                            declared.plural or declared.name,
                            row.id,
                            str(getattr(row, declared.title, "") or declared.name),
                            page_of(str(row.id), kind=declared.code),
                            label,
                            what,
                            who,
                            holds(declared.change),
                        )
                    )
    return found, cut


def judged(
    db: Any, model: type, needs: Sequence[Must], wanted: Sequence[Any]
) -> tuple[list[UUID], int, bool]:
    """``(the records that lack, how many were looked at, whether there are
    more)`` of one kind, for these needs as the records are."""
    table: Any = model.__table__  # type: ignore[attr-defined]
    life = model.__kind__.lifecycle  # type: ignore[attr-defined]
    rows = db.scalars(
        sa.select(model).where(*wanted).order_by(table.c.id).limit(SCAN + 1)
    ).all()
    out = []
    for row in rows[:SCAN]:
        reader = _reader(db, row.tenant_id, str(UUID(int=0)), lambda _: True)
        status = text_of(getattr(row, life.column)) if life.actions else ""
        declared = model.__kind__  # type: ignore[attr-defined]
        from_a_file = file_fields(declared)
        for need in needs:
            if need.names[0] in from_a_file and need.at == (FILE,):
                continue  # asked of a file only: no record is stopped by it
            if _over(declared, row) or not _fillable(declared, need.names, status):
                continue
            held = held_in(life, need) if need.at else frozenset()
            # a need of a step only: every record it would stop
            if held and status not in held:
                continue
            if _judge(reader, model, row, need, "", {}):
                out.append(row.id)
                break
    return out, len(rows[:SCAN]), len(rows) > SCAN


def lacking_ids(model: type, viewer: Viewer) -> list[UUID]:
    """The records of one kind that lack something this person may be told, for
    the kind's own list, which narrows them to what the person sees. Past
    ``SCAN`` candidates the filter is incomplete, as the whole list says."""
    declared = model.__kind__  # type: ignore[attr-defined]
    table: Any = model.__table__  # type: ignore[attr-defined]
    db = viewer.db
    # the organisation of this session, from the company's own needs' point of view
    needs = list(declared.must)
    tenant_id = db.scalar(sa.select(sa.func.public.app_current_tenant_id()))
    if tenant_id is not None:
        asked = company_needs(SimpleNamespace(db=db, tenant_id=tenant_id))
        needs = [need for need, _ in needs_of(declared, asked)]
    wanted = _candidates(table, declared, needs, set())
    if wanted is None:
        return []
    rows = db.scalars(
        sa.select(model).where(wanted).order_by(table.c.id).limit(SCAN)
    ).all()
    out = []
    for row in rows:
        reader = _reader(db, row.tenant_id, str(viewer.person_id), viewer.holds)
        said = missing(reader, model, row, standing=True, shown=True)
        if _told(reader, model, _clearable(declared, row, said))[0]:
            out.append(row.id)
    return out


__all__ = ["SCAN", "Lack", "judged", "lacking_ids", "lacks"]
