"""One category list, up to two levels, and the links a category needs.

Hours are NOT stored here: ``save_category`` tells the application's
``categories`` port (``CategorySaved``) with the category's id, and the shared
wiring writes them as clock targets. Every function runs in the CALLER's save
(flush only, never commit or open a savepoint) and takes ``scope`` as a keyword.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, datetime
from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from dotmac_ticketing import category_hours
from dotmac_ticketing.contracts import (
    CategorySaved,
    CategoryView,
    Holds,
    MissingNeededLinks,
    NeededLinkGroup,
    SaveCategory,
    TicketActor,
)
from dotmac_ticketing.models import (
    TenantTicket,
    TicketCategory,
    TicketCategoryLink,
    TicketLinkRow,
)
from dotmac_ticketing.ports import TicketingPorts, TicketingPortsNotInstalled
from dotmac_ticketing.ports import ticketing_ports as _installed
from dotmac_ticketing.rights import require_administer

_PRIORITIES = ("low", "medium", "high", "urgent")


def _tenant(scope: TenantScope) -> UUID:
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-ticketing requires an explicit TenantScope")
    return scope.tenant_id


def _ports(ports: TicketingPorts | None) -> TicketingPorts | None:
    if ports is not None:
        return ports
    try:
        return _installed()
    except TicketingPortsNotInstalled:
        return None


def _by_code(db: Session, scope: TenantScope, code: str) -> TicketCategory | None:
    return db.scalar(
        select(TicketCategory).where(
            TicketCategory.tenant_id == _tenant(scope), TicketCategory.code == code
        )
    )


def save_category(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    category: SaveCategory,
    expected_version: int | None = None,
    ports: TicketingPorts | None = None,
) -> UUID:
    """Add a category, or change the one with this code (then ``expected_version``
    is required). Retire one with ``active=False``: it stays on old tickets and
    cannot be chosen. Two levels at most; a parent with children cannot become a
    child."""
    require_administer(actor, holds)
    code = (category.code or "").strip().lower()
    name = (category.name or "").strip()
    if not code or len(code) > 80 or not name or len(name) > 200:
        raise BadRequestError("a category needs a code (1-80) and a name (1-200)")
    if category.default_priority is not None and (
        category.default_priority.value not in _PRIORITIES
    ):
        raise BadRequestError("unknown default priority")
    for hours in (category.response_hours, category.resolution_hours):
        if hours is not None and hours < 1:
            raise BadRequestError("hours must be at least 1")
    tenant = _tenant(scope)
    parent: TicketCategory | None = None
    if category.parent_code:
        parent = _by_code(db, scope, category.parent_code.strip().lower())
        if parent is None:
            raise NotFoundError("the parent category was not found")
        if parent.parent_id is not None:
            raise BadRequestError("categories go two levels deep at most")
    row = _by_code(db, scope, code)
    if row is not None and parent is not None:
        has_children = db.scalar(
            select(TicketCategory.id)
            .where(
                TicketCategory.tenant_id == tenant, TicketCategory.parent_id == row.id
            )
            .limit(1)
        )
        if has_children is not None or parent.id == row.id:
            raise BadRequestError("a category with children cannot be a child")
    values = {
        "parent_id": parent.id if parent else None,
        "name": name,
        "description": category.description,
        "colour": category.colour,
        "icon": category.icon,
        "position": category.position,
        "default_priority": category.default_priority.value
        if category.default_priority
        else None,
        "default_team_id": category.default_team_id,
        "active": category.active,
    }
    for name in (
        "counts_as_complaint",
        "stops_waiting",
        "stops_on_hold",
        "stops_pending",
    ):
        if getattr(category, name) is not None:
            values[name] = getattr(category, name)
    returned = moved = False
    if row is None:
        row = TicketCategory(
            id=uuid4(), tenant_id=tenant, code=code, version=1, **values
        )
        db.add(row)
        db.flush()
        change = "added" if category.active else "retired"
    else:
        if expected_version is None:
            raise BadRequestError(
                f"category {code!r} exists; give its version to change it"
            )
        was_active = row.active
        returned = category.active and not was_active
        moved = row.parent_id != values["parent_id"]
        if row.version != expected_version:
            raise ConflictError(f"category {code!r} changed; reload it")
        unchanged = all(getattr(row, key) == value for key, value in values.items())
        if unchanged and (
            category.response_hours is None and category.resolution_hours is None
        ):
            # Nothing changes: no new version, no event. (The hours are not
            # stored here, so they cannot be compared: they are told when given.)
            return row.id
        if not unchanged:
            result = db.execute(
                update(TicketCategory)
                .where(
                    TicketCategory.tenant_id == tenant,
                    TicketCategory.id == row.id,
                    TicketCategory.version == expected_version,
                )
                .values(**values, version=expected_version + 1)
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                raise ConflictError(f"category {code!r} changed; reload it")
            db.flush()
            db.refresh(row)
        change = "retired" if was_active and not category.active else "changed"
    now = datetime.now(UTC)
    said = not (category.response_hours is None and category.resolution_hours is None)
    held = None
    today = (
        category_hours.company_day(db, tenant, now)
        if said or returned or moved
        else None
    )
    if said:
        held = category_hours.record(
            db,
            scope=scope,
            category_id=row.id,
            from_day=today,
            response_hours=category.response_hours,
            resolution_hours=category.resolution_hours,
            set_by=actor.party_id,
            now=now,
        )
        held.told_at = now
    elif returned or moved:
        held = category_hours.in_force(db, scope=scope, category_id=row.id, day=today)
    wired = _ports(ports)
    if wired is not None and wired.categories is not None:
        # a priority's own hours retire, come back and move with their category
        own = (
            category_hours.priorities_set(
                db,
                scope=scope,
                category_id=row.id,
                day=today or category_hours.company_day(db, tenant, now),
            )
            if returned or moved or change == "retired"
            else ()
        )
        for hours_of in own:
            wired.categories.saved(
                db,
                scope,
                CategorySaved(
                    category_id=row.id,
                    code=row.code,
                    parent_code=parent.code if parent else None,
                    change=change,  # type: ignore[arg-type]
                    active=row.active,
                    version=row.version,
                    response_hours=hours_of.response_hours,
                    resolution_hours=hours_of.resolution_hours,
                    hours_said=True,
                    priority=hours_of.priority,
                ),
            )
        wired.categories.saved(
            db,
            scope,
            CategorySaved(
                category_id=row.id,
                code=row.code,
                parent_code=parent.code if parent else None,
                change=change,  # type: ignore[arg-type]
                active=row.active,
                version=row.version,
                response_hours=None if held is None else held.response_hours,
                resolution_hours=None if held is None else held.resolution_hours,
                hours_said=held is not None,
            ),
        )
    return row.id


def category_path(
    db: Session, *, scope: TenantScope, category_id: UUID | None
) -> tuple[str, ...]:
    """The codes from the category up to its top parent, nearest first (empty for
    no category)."""
    if category_id is None:
        return ()
    tenant = _tenant(scope)
    path: list[str] = []
    seen: set[UUID] = set()
    current: UUID | None = category_id
    while current is not None and current not in seen and len(path) < 4:
        seen.add(current)
        row = db.execute(
            select(TicketCategory.code, TicketCategory.parent_id).where(
                TicketCategory.tenant_id == tenant, TicketCategory.id == current
            )
        ).one_or_none()
        if row is None:
            break
        path.append(row[0])
        current = row[1]
    return tuple(path)


def category_version(db: Session, *, scope: TenantScope, category_id: UUID) -> int:
    """The category's version now (what ``set_needed_links`` and the category
    save compare against)."""
    found = db.scalar(
        select(TicketCategory.version).where(
            TicketCategory.tenant_id == _tenant(scope),
            TicketCategory.id == category_id,
        )
    )
    if found is None:
        raise NotFoundError("the category was not found")
    return found


def set_needed_links(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    category_id: UUID,
    expected_version: int,
    groups: Sequence[NeededLinkGroup],
    ports: TicketingPorts | None = None,
) -> None:
    """Replace the links a ticket of this category needs. Each group needs one of
    its kinds; a kind alone in its group is required. A kind sits in one group."""
    require_administer(actor, holds)
    tenant = _tenant(scope)
    current_version = db.scalar(
        select(TicketCategory.version).where(
            TicketCategory.tenant_id == tenant, TicketCategory.id == category_id
        )
    )
    if current_version is None:
        raise NotFoundError("the category was not found")
    if current_version != expected_version:
        raise ConflictError("the category changed; reload it")
    declared = {k.code for k in (_ports(ports).link_kinds if _ports(ports) else ())}
    seen: set[str] = set()
    for group in groups:
        if not group.kinds:
            raise BadRequestError("a group of needed links cannot be empty")
        for kind in group.kinds:
            if kind in seen:
                raise BadRequestError(f"link kind {kind!r} is in two groups")
            if declared and kind not in declared:
                raise BadRequestError(f"link kind {kind!r} is not declared")
            seen.add(kind)
    current = _needed(db, tenant, [category_id]).get(category_id, ())
    wanted = tuple(NeededLinkGroup(tuple(sorted(g.kinds))) for g in groups)
    if sorted(tuple(sorted(g.kinds)) for g in current) == sorted(
        g.kinds for g in wanted
    ):
        return  # nothing changes: no new version
    # The category's version moves with its links, so two editors cannot both
    # think they saved the last word: the second one finds a new version.
    moved = db.execute(
        update(TicketCategory)
        .where(TicketCategory.tenant_id == tenant, TicketCategory.id == category_id)
        .where(TicketCategory.version == expected_version)
        .values(version=expected_version + 1)
        .execution_options(synchronize_session=False)
    )
    if moved.rowcount != 1:
        raise ConflictError("the category changed while it was being saved")
    db.execute(
        delete(TicketCategoryLink).where(
            TicketCategoryLink.tenant_id == tenant,
            TicketCategoryLink.category_id == category_id,
        )
    )
    for number, group in enumerate(groups, start=1):
        for kind in group.kinds:
            db.add(
                TicketCategoryLink(
                    id=uuid4(),
                    tenant_id=tenant,
                    category_id=category_id,
                    link_kind=kind,
                    any_of=number,
                )
            )
    db.flush()


def needed_links(
    db: Session, *, scope: TenantScope, category_id: UUID
) -> tuple[NeededLinkGroup, ...]:
    """What a ticket of this category must be linked to."""
    return _needed(db, _tenant(scope), (category_id,)).get(category_id, ())


def _needed(
    db: Session, tenant: UUID, category_ids: Collection[UUID]
) -> dict[UUID, tuple[NeededLinkGroup, ...]]:
    if not category_ids:
        return {}
    rows = db.scalars(
        select(TicketCategoryLink)
        .where(
            TicketCategoryLink.tenant_id == tenant,
            TicketCategoryLink.category_id.in_(list(category_ids)),
        )
        .order_by(TicketCategoryLink.any_of, TicketCategoryLink.link_kind)
    ).all()
    grouped: dict[UUID, dict[int, list[str]]] = {}
    for r in rows:
        grouped.setdefault(r.category_id, {}).setdefault(r.any_of, []).append(
            r.link_kind
        )
    return {
        cid: tuple(NeededLinkGroup(tuple(kinds)) for _, kinds in sorted(g.items()))
        for cid, g in grouped.items()
    }


def category_tree(db: Session, *, scope: TenantScope) -> tuple[CategoryView, ...]:
    """Every category (retired ones included, marked) as a tree of two levels."""
    tenant = _tenant(scope)
    rows = list(
        db.scalars(
            select(TicketCategory)
            .where(TicketCategory.tenant_id == tenant)
            .order_by(TicketCategory.position, TicketCategory.code)
        ).all()
    )
    needed = _needed(db, tenant, [r.id for r in rows])
    codes = {r.id: r.code for r in rows}

    def view(r: TicketCategory, children: tuple[CategoryView, ...]) -> CategoryView:
        return CategoryView(
            id=r.id,
            code=r.code,
            name=r.name,
            parent_code=codes.get(r.parent_id) if r.parent_id else None,
            colour=r.colour,
            icon=r.icon,
            position=r.position,
            default_priority=r.default_priority,
            default_team_id=r.default_team_id,
            active=r.active,
            version=r.version,
            needed=needed.get(r.id, ()),
            children=children,
        )

    kids: dict[UUID, list[TicketCategory]] = {}
    for r in rows:
        if r.parent_id is not None:
            kids.setdefault(r.parent_id, []).append(r)
    return tuple(
        view(r, tuple(view(c, ()) for c in kids.get(r.id, ())))
        for r in rows
        if r.parent_id is None
    )


# ── what the ticket commands use ────────────────────────────────────────────


def choose(
    db: Session,
    scope: TenantScope,
    code: str,
    *,
    current_id: UUID | None = None,
) -> TicketCategory:
    """The category a ticket may be given: it must exist and be active (the one
    the ticket already has stays allowed after it is retired)."""
    row = _by_code(db, scope, (code or "").strip().lower())
    if row is None:
        raise BadRequestError("unknown category")
    if not row.active and row.id != current_id:
        raise BadRequestError("this category is no longer in use")
    return row


def codes_of(
    db: Session, scope: TenantScope, ids: Collection[UUID | None]
) -> Mapping[UUID, str]:
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    rows = db.execute(
        select(TicketCategory.id, TicketCategory.code).where(
            TicketCategory.tenant_id == _tenant(scope), TicketCategory.id.in_(wanted)
        )
    ).all()
    return dict(rows)


def missing_groups(
    db: Session,
    scope: TenantScope,
    category_id: UUID,
    held_kinds: Collection[str],
) -> tuple[NeededLinkGroup, ...]:
    """The groups of needed links with none of their kinds held."""
    groups = _needed(db, _tenant(scope), [category_id]).get(category_id, ())
    held = set(held_kinds)
    return tuple(g for g in groups if not held.intersection(g.kinds))


def require_links(
    db: Session, scope: TenantScope, category_id: UUID, held_kinds: Collection[str]
) -> None:
    """Refuse, naming the kinds, when a needed group has none of its kinds."""
    missing = missing_groups(db, scope, category_id, held_kinds)
    if missing:
        raise MissingNeededLinks(missing)


def held_kinds(
    db: Session,
    scope: TenantScope,
    ticket_id: UUID,
    ports: TicketingPorts | None = None,
) -> set[str]:
    """The link kinds a ticket has: rows the module holds, plus what the
    application's link port answers for the kinds it holds."""
    tenant = _tenant(scope)
    kinds = set(
        db.scalars(
            select(TicketLinkRow.kind).where(
                TicketLinkRow.tenant_id == tenant, TicketLinkRow.ticket_id == ticket_id
            )
        ).all()
    )
    wired = _ports(ports)
    if wired is not None and wired.links is not None:
        for ref in wired.links.links_of(db, scope, [ticket_id]).get(ticket_id, ()):
            kinds.add(ref.kind)
    return kinds


def missing_links(
    db: Session,
    *,
    scope: TenantScope,
    ticket_id: UUID,
    ports: TicketingPorts | None = None,
) -> tuple[NeededLinkGroup, ...]:
    """The needed link groups this ticket's category still lacks."""
    category_id = db.scalar(
        select(TenantTicket.category_id).where(
            TenantTicket.tenant_id == _tenant(scope), TenantTicket.id == ticket_id
        )
    )
    if category_id is None:
        return ()
    return missing_groups(
        db, scope, category_id, held_kinds(db, scope, ticket_id, ports)
    )
