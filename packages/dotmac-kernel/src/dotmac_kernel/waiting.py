"""What waits for a person's decision.

Two sources. A record under a running approval process waits through that
process, which the app's approvals module says (`install_process_road`). Every
other record waits where an action marked ``decides=True`` can start from its
status: for who holds that action's right, sees the record and is not kept from
deciding it (``resource(others_decide=)``). One query per kind, and only for the
kinds of loaded modules.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.dataset_query import _ids_seen, record_shown
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.doctype_resource import loaded_resources
from dotmac_kernel.lists import STAFF, ListContext, rights_of
from dotmac_kernel.models import Tenant
from dotmac_kernel.page_addresses import page_of
from dotmac_kernel.permissions import UndeclaredPermissionError
from dotmac_kernel.record_actions import without_its_module

#: Counted per kind no further than this.
LIMIT: Final = 100


@dataclass(frozen=True, slots=True)
class ProcessRoad:
    """Said by the module that runs approval processes."""

    #: ``subjects(ctx)``: a select of the ids, as text, under a running process.
    subjects: Callable[[ListContext], Any]
    #: ``decides(ctx, record_id)``: this person is asked to decide it now.
    decides: Callable[[ListContext, UUID], bool]


_ROAD: list[ProcessRoad] = []


def install_process_road(road: ProcessRoad) -> None:
    _ROAD[:] = [road]


@dataclass(frozen=True, slots=True)
class WaitingKind:
    """The records of one kind that wait for this person."""

    code: str
    label: str
    #: The kind's list, and the filter that shows them there.
    list_code: str
    filters: dict[str, str]
    #: At most ``LIMIT``; ``more`` says there are further ones.
    count: int
    more: bool
    #: ``None`` where the records don't keep when they were made.
    oldest: datetime | None


@dataclass(frozen=True, slots=True)
class MenuCount:
    """A number beside a menu entry."""

    #: Only asked for who holds it.
    right: str
    #: ``count(ctx)``: the text to show; "" shows none.
    count: Callable[[ListContext], str]


_COUNTS: dict[str, MenuCount] = {}


def install_menu_count(code: str, count: MenuCount) -> None:
    """``code`` is the menu entry's."""
    _COUNTS[code] = count


def menu_count(code: str) -> MenuCount | None:
    return _COUNTS.get(code)


#: ``source(ctx)``: what waits for this person that is no record's action.
_SOURCES: dict[str, Callable[[ListContext], WaitingKind | None]] = {}


def install_waiting_source(
    code: str, source: Callable[[ListContext], WaitingKind | None]
) -> None:
    _SOURCES[code] = source


def _holder(ctx: ListContext) -> Callable[[Any], bool]:
    """The person's rights, each asked once: what waits is spread over every
    module, so a page's own rights don't cover it."""
    tenant: Any = ctx.db.get(Tenant, ctx.tenant_id)
    seen: dict[str, bool] = {}

    def one(code: str) -> bool:
        if code in ctx.permissions:
            return True
        if code not in seen:
            try:
                seen[code] = authorize_party(
                    ctx.db, tenant=tenant, party=ctx.actor, code=code
                )
            except UndeclaredPermissionError:
                seen[code] = False
        return seen[code]

    return lambda rights: all(one(code) for code in rights_of(rights))


def rights_holder(ctx: ListContext) -> Callable[[Any], bool]:
    """For a list that is spread over every module, as this one is."""
    return _holder(ctx)


def _waiting(
    ctx: ListContext, item: Any, holds: Callable[[Any], bool]
) -> tuple[Any, list[Any], Any] | None:
    """The table, the conditions and the statuses of what waits, or nothing."""
    kind = item.model.__kind__
    steps = [a for a in kind.lifecycle.actions if a.decides]
    mine = [a for a in steps if holds(a.right) and not without_its_module(a)]
    if not mine:
        return None
    viewer = Viewer(UUID(ctx.actor_id), holds, ctx.audience, db=ctx.db)
    seen = _ids_seen(kind.code, TenantScope(ctx.tenant_id), viewer)
    if not seen:
        return None
    states = sorted(set.intersection(*(set(a.from_states) for a in steps)))
    table: Any = item.model.__table__
    conditions = [
        table.c.tenant_id == ctx.tenant_id,
        table.c[kind.lifecycle.column].in_(states),
        sa.and_(*(table.c.id.in_(found) for found in seen)),
    ]
    # kept from a row only where every one of their actions is
    said = item.others_decide or {}
    kept = [
        said[a.code](ctx.db, ctx.tenant_id, viewer.person_id)
        for a in mine
        if a.code in said
    ]
    if len(kept) == len(mine):
        conditions.append(sa.not_(sa.func.coalesce(sa.and_(*kept), sa.false())))
    return table, conditions, states


def waiting_kinds(ctx: ListContext) -> tuple[WaitingKind, ...]:
    """Per kind how many wait for this person and since when, oldest first.
    Records under a running process are left to the process."""
    if ctx.audience != STAFF:
        return ()
    found = []
    holds = _holder(ctx)
    for item in loaded_resources():
        asked = _waiting(ctx, item, holds)
        if asked is None:
            continue
        table, conditions, states = asked
        if _ROAD:
            under = _ROAD[0].subjects(ctx)
            conditions.append(sa.cast(table.c.id, sa.String).not_in(under))
        made = table.c.get("created_at")
        since = sa.null() if made is None else made
        first = (
            sa.select(since.label("since"))
            .where(*conditions)
            .order_by(*(() if made is None else (made,)))
            .limit(LIMIT + 1)
            .subquery()
        )
        count, oldest = ctx.db.execute(
            sa.select(sa.func.count(), sa.func.min(first.c.since))
        ).one()
        if not count:
            continue
        kind = item.model.__kind__
        column = kind.lifecycle.column
        found.append(
            WaitingKind(
                code=kind.code,
                label=kind.plural or kind.name,
                list_code=item.kind.declared.spec.code,
                filters={column: states[0]} if len(states) == 1 else {},
                count=min(count, LIMIT),
                more=count > LIMIT,
                oldest=oldest,
            )
        )
    found += [one for source in _SOURCES.values() if (one := source(ctx))]
    # oldest first; those that don't say since when come last
    return tuple(
        sorted(
            found,
            key=lambda one: (one.oldest is None, str(one.oldest or ""), one.label),
        )
    )


def decides_now(ctx: ListContext, model: Any, record_id: UUID) -> bool:
    """Whether this person is the one to decide this record now."""
    if ctx.audience != STAFF:
        return False
    table: Any = model.__table__
    if _ROAD:
        under = _ROAD[0].subjects(ctx).subquery()
        running = ctx.db.execute(
            sa.select(sa.literal(True)).where(
                sa.exists().where(under.c[0] == str(record_id))
            )
        ).first()
        if running:
            return _ROAD[0].decides(ctx, record_id)
    for item in loaded_resources():
        if item.model is model:
            asked = _waiting(ctx, item, _holder(ctx))
            if asked is None:
                return False
            _, conditions, _ = asked
            return (
                ctx.db.execute(
                    sa.select(table.c.id).where(*conditions, table.c.id == record_id)
                ).first()
                is not None
            )
    return False


# ── What waits for me ───────────────────────────────────────────────────────

#: Where a module says its part. Declared by the module that composes the list;
#: only the entries of modules that are on at that moment are read.
WORK_POINT: Final = "staff_workspace.work"
MINE: Final = "mine"
#: Held by nobody.
FREE: Final = "free"
#: Everything of my teams, whoever holds it.
TEAM: Final = "team"


#: Where a module says who is in my team (a reporting line, a team or queue).
TEAM_POINT: Final = "staff_workspace.teams"


@dataclass(frozen=True)
class Work:
    code: str


@dataclass(frozen=True)
class WorkTeam:
    code: str
    #: The ids of the teams and queues the asking person is in.
    teams: Callable[[ListContext], Any] | None = None
    #: The people who are the asking person's team.
    people: Callable[[ListContext], Any] | None = None
    #: The people the asking person leads today, and the teams they lead: what a
    #: team's figures are of. Being in a team is not leading it.
    leads: Callable[[ListContext], Any] | None = None
    leads_teams: Callable[[ListContext], Any] | None = None
    #: Of these people, who no longer works here (from the last day on). They
    #: are led by nobody, whatever a membership or a position still says.
    gone: Callable[[ListContext, Any], Any] | None = None


@dataclass(frozen=True, slots=True)
class MyTeam:
    teams: frozenset[Any] = frozenset()
    people: frozenset[UUID] = frozenset()
    #: Whether a loaded module says who is in which team at all.
    says_teams: bool = False
    led: frozenset[UUID] = frozenset()
    led_teams: frozenset[Any] = frozenset()


@dataclass(frozen=True)
class WorkSource(Work):
    """Records of one kind as work. Who sees them and what may be pressed is the
    kind's own; nothing is copied or stored."""

    model: Any
    #: The column that names the person who has it.
    holder: str
    #: The statuses in which it waits.
    statuses: tuple[str, ...]
    #: The column that names its team or queue.
    team: str = ""
    #: By when.
    due: str = ""
    #: ``(column, values)`` that come first.
    first: tuple[str, tuple[str, ...]] = ("", ())
    #: The record's own actions, by their code; "" shows no button.
    take: str = ""
    finish: str = ""


@dataclass(frozen=True)
class WorkRows(Work):
    """Work a column can't say: ``rows(ctx, view, holds, my_team)``.

    The kernel checks what comes back and does not take the module's word. It
    says ``model``, the kind the rows are records of (rows the person doesn't
    see are left out), or ``right``, held or nothing is asked, or both."""

    rows: Callable[
        [ListContext, str, Callable[[Any], bool], MyTeam], Sequence[WorkItem]
    ]
    model: Any = None
    right: str = ""

    def __post_init__(self) -> None:
        if self.model is None and not self.right:
            raise ValueError(f"{self.code}: say model or right, to check the rows by")


@dataclass(frozen=True, slots=True)
class WorkPress:
    """One of the record's own actions, offered on a row of the list."""

    list_code: str
    action: str
    label: Any
    version: str


@dataclass(frozen=True, slots=True)
class WorkItem:
    source: str
    record_id: str
    title: str
    #: What sort of thing it is, in words.
    kind: Any
    #: ``MINE``, ``FREE`` or ``TEAM`` (another person's).
    held: str
    href: str = ""
    since: datetime | None = None
    due: date | datetime | None = None
    first: bool = False
    take: WorkPress | None = None
    finish: WorkPress | None = None


def work_items(ctx: ListContext, view: str = MINE) -> tuple[WorkItem, ...]:
    """What waits, at most ``LIMIT`` of each source, in no order of its own."""
    if ctx.audience != STAFF or view not in (MINE, FREE, TEAM):
        return ()
    holds = _holder(ctx)
    try:
        sources = active_contributions(WORK_POINT)
    except ContributionError:  # no module composes such a list
        sources = ()
    team = my_team(ctx)
    found: list[WorkItem] = []
    for source in sources:
        if isinstance(source, WorkRows):
            found += _checked(ctx, source, view, holds, team)
        elif isinstance(source, WorkSource):
            found += _record_work(ctx, source, view, holds, team)
    if view == MINE:
        found += _decisions(ctx, holds)
    return tuple(found)


def _checked(
    ctx: ListContext,
    source: WorkRows,
    view: str,
    holds: Callable[[Any], bool],
    team: MyTeam,
) -> list[WorkItem]:
    if source.right and not holds(source.right):
        return []
    found = list(source.rows(ctx, view, holds, team))
    if source.model is None or not found:
        return found
    seen = work_seen(ctx, source.model, holds)
    if seen is None:
        return []
    keep = {item.record_id for item in found}
    for ids in seen:
        column = ids.selected_columns[0]
        wanted = [UUID(value) for value in keep]
        keep &= {str(v) for v in ctx.db.scalars(ids.where(column.in_(wanted)))}
    shown = [item for item in found if item.record_id in keep]
    if shown:
        # The list shows their titles: a read of the private ones is written.
        viewer = Viewer(UUID(ctx.actor_id), holds, ctx.audience, db=ctx.db)
        record_shown(
            ctx.db,
            TenantScope(ctx.tenant_id),
            viewer,
            source.model.__kind__.code,
            [UUID(item.record_id) for item in shown],
        )
    return shown


def my_team(ctx: ListContext) -> MyTeam:
    """Everything the loaded modules say of who is in my team."""
    try:
        said: Any = active_contributions(TEAM_POINT)
    except ContributionError:
        return MyTeam()
    teams: set[Any] = set()
    people: set[UUID] = set()
    says_teams = False
    for one in said:
        if one.teams is not None:
            says_teams = True
            teams.update(one.teams(ctx))
        if one.people is not None:
            people.update(one.people(ctx))
    me = {UUID(ctx.actor_id)}
    led: set[UUID] = set()
    led_teams: set[Any] = set()
    for one in said:
        if one.leads is not None:
            led.update(one.leads(ctx))
        if one.leads_teams is not None:
            led_teams.update(one.leads_teams(ctx))
    for one in said:
        if one.gone is not None and led:
            led.difference_update(one.gone(ctx, sorted(led, key=str)))
    return MyTeam(
        frozenset(teams),
        frozenset(people - me),
        says_teams,
        frozenset(led - me),
        frozenset(led_teams),
    )


def work_seen(
    ctx: ListContext, model: Any, holds: Callable[[Any], bool]
) -> list[Any] | None:
    """For ``WorkRows``: the ids of this kind the person sees, one select for
    each data object that lists it; ``None`` when they see none."""
    viewer = Viewer(UUID(ctx.actor_id), holds, ctx.audience, db=ctx.db)
    return _ids_seen(model.__kind__.code, TenantScope(ctx.tenant_id), viewer) or None


def _record_work(
    ctx: ListContext,
    source: WorkSource,
    view: str,
    holds: Callable[[Any], bool],
    mine: MyTeam,
) -> list[WorkItem]:
    item = next((r for r in loaded_resources() if r.model is source.model), None)
    if item is None:
        return []
    kind = source.model.__kind__
    viewer = Viewer(UUID(ctx.actor_id), holds, ctx.audience, db=ctx.db)
    seen = _ids_seen(kind.code, TenantScope(ctx.tenant_id), viewer)
    if not seen:
        return []
    table: Any = source.model.__table__
    holder = table.c[source.holder]
    conditions = [
        table.c.tenant_id == ctx.tenant_id,
        table.c[kind.lifecycle.column].in_(source.statuses),
        sa.and_(*(table.c.id.in_(ids) for ids in seen)),
    ]
    team = table.c[source.team] if source.team else None
    if view == MINE:
        conditions.append(holder == viewer.person_id)
    elif view == FREE:
        conditions.append(holder.is_(None))
        # nobody's, or of a queue I am in; where nobody says teams, all
        if team is not None and mine.says_teams:
            conditions.append(sa.or_(team.is_(None), team.in_(list(mine.teams))))
    else:
        theirs = [holder.in_(list(mine.people))] if mine.people else []
        if team is not None and mine.teams:
            theirs.append(team.in_(list(mine.teams)))
        if not theirs:
            return []
        conditions.append(sa.or_(*theirs))
    since = table.c.get("created_at")
    due = table.c[source.due] if source.due else None
    column, values = source.first
    urgent = table.c[column].in_(values) if column else sa.false()
    order = [sa.case((urgent, 0), else_=1)]
    if due is not None:
        order.append(due.asc().nulls_last())
    if since is not None:
        order.append(since)
    rows = ctx.db.execute(
        sa.select(
            table.c.id,
            table.c[kind.title].label("title"),
            holder.label("holder"),
            (sa.null() if since is None else since).label("since"),
            (sa.null() if due is None else due).label("due"),
            urgent.label("first"),
        )
        .where(*conditions)
        .order_by(*order)
        .limit(LIMIT)
    ).all()
    if not rows:
        return []
    # A title only ``sees_all`` shows is written down, or the list is refused.
    scope = TenantScope(ctx.tenant_id)
    record_shown(ctx.db, scope, viewer, kind.code, [row.id for row in rows])
    presses = _presses(ctx, item, source, [str(row.id) for row in rows], holds)
    return [
        WorkItem(
            source=source.code,
            record_id=str(row.id),
            title=str(row.title or ""),
            kind=kind.name,
            held=MINE
            if row.holder == viewer.person_id
            else FREE
            if row.holder is None
            else TEAM,
            href=page_of(str(row.id), kind=kind.code),
            since=row.since,
            due=row.due,
            first=bool(row.first),
            **presses.get(str(row.id), {}),
        )
        for row in rows
    ]


def _presses(
    ctx: ListContext,
    item: Any,
    source: WorkSource,
    ids: list[str],
    holds: Callable[[Any], bool],
) -> dict[str, dict[str, WorkPress]]:
    """By record, the own actions this person may press on it now."""
    spec = item.kind.declared.spec
    wanted = {}
    for slot in ("take", "finish"):
        code = getattr(source, slot)
        if not code:
            continue
        action = spec.action(code)
        if holds(action.permission) and not without_its_module(action):
            wanted[slot] = action
    if not wanted:
        return {}
    # the record's list judges with the rights its own page would have
    rights = {spec.read}
    rights.update(r for a in wanted.values() for r in rights_of(a.permission))
    there = replace(ctx, permissions=frozenset(r for r in rights if holds(r)))
    if spec.read not in there.permissions:
        return {}
    found: dict[str, dict[str, WorkPress]] = {}
    for record_id, row in spec.reader.records(there, ids).items():
        version = "" if spec.version is None else str(spec.version.of(row))
        found[record_id] = {
            slot: WorkPress(spec.code, action.code, action.label, version)
            for slot, action in wanted.items()
            if action.applies_to is None or action.applies_to(row)
        }
    return found


def _decisions(ctx: ListContext, holds: Callable[[Any], bool]) -> list[WorkItem]:
    """Records waiting for this person's decision outside an approval process;
    the process's own items are its module's to say."""
    found: list[WorkItem] = []
    for item in loaded_resources():
        asked = _waiting(ctx, item, holds)
        if asked is None:
            continue
        table, conditions, _ = asked
        if _ROAD:
            under = _ROAD[0].subjects(ctx)
            conditions = [*conditions, sa.cast(table.c.id, sa.String).not_in(under)]
        kind = item.model.__kind__
        made = table.c.get("created_at")
        rows = ctx.db.execute(
            sa.select(
                table.c.id,
                table.c[kind.title].label("title"),
                (sa.null() if made is None else made).label("since"),
            )
            .where(*conditions)
            .order_by(*(() if made is None else (made,)))
            .limit(LIMIT)
        ).all()
        if rows:
            viewer = Viewer(UUID(ctx.actor_id), holds, ctx.audience, db=ctx.db)
            record_shown(
                ctx.db,
                TenantScope(ctx.tenant_id),
                viewer,
                kind.code,
                [row.id for row in rows],
            )
        found += [
            WorkItem(
                source="decisions",
                record_id=str(row.id),
                title=str(row.title or ""),
                kind=kind.name,
                held=MINE,
                href=page_of(str(row.id), kind=kind.code),
                since=row.since,
            )
            for row in rows
        ]
    return found


__all__ = [
    "FREE",
    "LIMIT",
    "MINE",
    "MyTeam",
    "TEAM",
    "TEAM_POINT",
    "WORK_POINT",
    "Work",
    "WorkItem",
    "WorkPress",
    "WorkRows",
    "WorkSource",
    "WorkTeam",
    "my_team",
    "work_items",
    "work_seen",
    "MenuCount",
    "install_menu_count",
    "menu_count",
    "ProcessRoad",
    "WaitingKind",
    "decides_now",
    "install_process_road",
    "install_waiting_source",
    "rights_holder",
    "waiting_kinds",
]
