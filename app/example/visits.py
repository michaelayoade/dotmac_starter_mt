"""What a visit takes from other modules, as this application composes them:
stock for the material used."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_files.models import TenantFileLink, TenantStoredFile
from dotmac_inventory import STOCK_USE
from dotmac_inventory.holding import place_of
from dotmac_inventory.models import Item, StockBalance
from dotmac_kernel.display import company_zone
from dotmac_kernel.models import Party
from dotmac_procurement.models import VendorPerson
from dotmac_sales.models import SalesOrderLine
from dotmac_work_orders import (
    bind_carried,
    bind_crew,
    bind_leads,
    bind_pictures,
    bind_planner,
    bind_stock,
)
from dotmac_work_orders.field import outside_on_visits
from dotmac_work_orders.models import WorkOrder
from dotmac_work_orders.planning import choose
from dotmac_work_orders.records import bind_order_of_line
from dotmac_workforce.candidates import gone_by
from dotmac_workforce.models import (
    TeamMembership,
    WorkerSkill,
    WorkforceAvailability,
    WorkforceShift,
    WorkforceSkill,
    WorkforceTeam,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session


def _order_of_line(db: Session, tenant_id: UUID, line_id: UUID) -> UUID | None:
    return db.scalar(
        select(SalesOrderLine.order_id).where(
            SalesOrderLine.tenant_id == tenant_id, SalesOrderLine.id == line_id
        )
    )


class _Carried:
    """What the place a visit takes its material from holds, by item code."""

    def find(
        self,
        db: Session,
        tenant_id: UUID,
        warehouse_id: UUID,
        code: str,
        quantity: Decimal,
    ) -> UUID | None:
        return db.scalar(
            select(Item.id)
            .join(
                StockBalance,
                (StockBalance.tenant_id == Item.tenant_id)
                & (StockBalance.item_id == Item.id),
            )
            .where(
                Item.tenant_id == tenant_id,
                Item.sku == code,
                StockBalance.warehouse_id == warehouse_id,
                StockBalance.quantity_on_hand >= quantity,
            )
        )

    def names(
        self, db: Session, tenant_id: UUID, items: Sequence[UUID]
    ) -> Mapping[UUID, str]:
        rows = db.execute(
            select(Item.id, Item.name).where(
                Item.tenant_id == tenant_id, Item.id.in_(items)
            )
        )
        return {row.id: row.name for row in rows}

    def place_of(self, db: Session, tenant_id: UUID, installer: UUID) -> UUID | None:
        # a place is held by the vendor person's record, a visit names the party
        for record in db.scalars(
            select(VendorPerson.id)
            .where(
                VendorPerson.tenant_id == tenant_id,
                VendorPerson.person_id == installer,
            )
            # a current record first: "active" sorts before "ended"
            .order_by(VendorPerson.status, VendorPerson.id)
        ):
            if found := place_of(db, tenant_id, "installer", record):
                return found
        return None


class _Crew:
    """Workforce's skills, leave and shifts, and the other visits at that time."""

    def people(self, db: Session, tenant_id: UUID) -> Sequence[tuple[UUID, str]]:
        held: set[str] = set()
        for model in (TeamMembership, WorkerSkill):
            held.update(
                db.scalars(
                    select(model.worker_reference).where(model.tenant_id == tenant_id)
                )
            )
        ids = []
        for reference in held:
            try:
                ids.append(UUID(reference))
            except ValueError:
                continue
        gone = gone_by(db, tenant_id, ids, datetime.now(UTC))
        rows = db.execute(
            select(Party.id, Party.display_name)
            .where(
                Party.tenant_id == tenant_id,
                Party.id.in_([one for one in ids if one not in gone]),
            )
            .order_by(Party.display_name, Party.id)
        )
        return [(row.id, row.display_name) for row in rows]

    def against(self, db: Session, visit: WorkOrder, person: UUID) -> Sequence[str]:
        start = visit.scheduled_start
        end = None if start is None else visit.scheduled_end or _over(visit, start)
        return self.loaded(db, visit, [person], start, end)(visit, person)

    def loaded(
        self,
        db: Session,
        visit: WorkOrder,
        people: Sequence[UUID],
        first: datetime | None,
        last: datetime | None,
    ) -> Callable[[Any, UUID], Sequence[str]]:
        """Everything read once for these people and this span."""
        tenant = visit.tenant_id
        who = [str(person) for person in people]
        wanted = {s.strip() for s in (visit.skills or "").split(",") if s.strip()}
        skills: dict[str, set[str]] = defaultdict(set)
        if wanted:
            rows = db.execute(
                select(
                    WorkerSkill.worker_reference,
                    WorkforceSkill.code,
                    WorkforceSkill.name,
                )
                .join(WorkforceSkill, WorkerSkill.skill_id == WorkforceSkill.id)
                .where(
                    WorkerSkill.tenant_id == tenant,
                    WorkerSkill.worker_reference.in_(who),
                    WorkerSkill.ended_on.is_(None),
                )
            )
            for worker, code, name in rows:
                skills[worker].update((code.casefold(), name.casefold()))
        gone = {
            str(one)
            for one in gone_by(db, tenant, list(people), first or datetime.now(UTC))
        }
        spans: dict[str, dict[str, list[tuple[datetime, datetime]]]] = defaultdict(
            lambda: defaultdict(list)
        )
        others: dict[str, list[WorkOrder]] = defaultdict(list)
        rostered: set[str] = set()
        if first is not None and last is not None:
            available = select(
                WorkforceAvailability.worker_reference,
                WorkforceAvailability.available,
                WorkforceAvailability.starts_at,
                WorkforceAvailability.ends_at,
            ).where(
                WorkforceAvailability.tenant_id == tenant,
                WorkforceAvailability.worker_reference.in_(who),
                WorkforceAvailability.withdrawn_at.is_(None),
            )
            within = available.where(
                WorkforceAvailability.starts_at < last,
                WorkforceAvailability.ends_at > first,
            )
            for worker, _free, start, end in db.execute(
                within.where(WorkforceAvailability.available.is_(False))
            ):
                spans["away"][worker].append((start, end))
            # a person's own published shifts: people writes them as availability
            own = (
                WorkforceAvailability.available.is_(True),
                WorkforceAvailability.source_reference.like("people.rota:%"),
            )
            for worker, _, start, end in db.execute(within.where(*own)):
                spans["shift"][worker].append((start, end))
            rostered.update(
                row.worker_reference for row in db.execute(available.where(*own))
            )
            shifts = (
                select(
                    TeamMembership.worker_reference,
                    WorkforceShift.starts_at,
                    WorkforceShift.ends_at,
                )
                .join(WorkforceShift, WorkforceShift.team_id == TeamMembership.team_id)
                .where(
                    WorkforceShift.tenant_id == tenant,
                    TeamMembership.worker_reference.in_(who),
                    TeamMembership.left_at.is_(None),
                    WorkforceShift.ended_on.is_(None),
                )
            )
            rostered.update(row[0] for row in db.execute(shifts.distinct()))
            for worker, start, end in db.execute(
                shifts.where(
                    WorkforceShift.starts_at < last, WorkforceShift.ends_at > first
                )
            ):
                spans["shift"][worker].append((start, end))
            for other in db.scalars(
                select(WorkOrder).where(
                    WorkOrder.tenant_id == tenant,
                    WorkOrder.installer_id.in_(people),
                    WorkOrder.id != visit.id,
                    WorkOrder.status.in_(
                        ("scheduled", "dispatched", "in_progress", "paused")
                    ),
                    WorkOrder.scheduled_start < last,
                )
            ):
                others[str(other.installer_id)].append(other)

        def said(probe: Any, person: UUID) -> Sequence[str]:
            key, start = str(person), probe.scheduled_start
            found = [
                f"lacks {s}" for s in sorted(wanted) if s.casefold() not in skills[key]
            ]
            if key in gone:
                found.append("has left")
            if start is None:
                return found
            end = probe.scheduled_end or _over(probe, start)
            if any(s < end and e > start for s, e in spans["away"][key]):
                found.append("away then")
            # a company that records no shifts is told nothing about them
            if key in rostered and not any(
                s <= start and e >= end for s, e in spans["shift"][key]
            ):
                found.append("not on a shift then")
            found += [
                f"also on {other.public_id}"
                for other in others[key]
                if other.scheduled_start < end
                and (other.scheduled_end or _over(other, other.scheduled_start)) > start
            ]
            return found

        return said


def _over(visit: Any, start: datetime) -> datetime:
    return start + timedelta(minutes=visit.estimated_duration_minutes or 60)


def _pictures(db: Session, tenant_id: UUID, visit_id: UUID) -> int:
    """Read from the links themselves, under the name the pages store them."""
    return db.scalar(
        select(func.count())
        .select_from(TenantFileLink)
        .join(
            TenantStoredFile,
            (TenantStoredFile.tenant_id == TenantFileLink.tenant_id)
            & (TenantStoredFile.id == TenantFileLink.file_id),
        )
        .where(
            TenantFileLink.tenant_id == tenant_id,
            TenantFileLink.record_type == "work_orders.visit",
            TenantFileLink.record_id == visit_id,
            TenantFileLink.released_at.is_(None),
            TenantFileLink.superseded_at.is_(None),
            TenantStoredFile.detected_media_type.startswith("image/"),
        )
    )


def planning_people(db: Session, tenant_id: UUID) -> list[tuple[UUID, str, str]]:
    """Everybody who can be sent, once for each team they are in, and whoever
    else is on a visit: the page shows only those on a card its reader sees."""
    teams: dict[str, list[str]] = {}
    for reference, name in db.execute(
        select(TeamMembership.worker_reference, WorkforceTeam.name)
        .join(WorkforceTeam, WorkforceTeam.id == TeamMembership.team_id)
        .where(
            TeamMembership.tenant_id == tenant_id,
            TeamMembership.left_at.is_(None),
        )
        .order_by(WorkforceTeam.name)
    ):
        teams.setdefault(reference, []).append(name)
    crew = _Crew().people(db, tenant_id)
    others = outside_on_visits(db, tenant_id, [person for person, _ in crew])
    return [
        (person, name, team)
        for person, name in (*crew, *others)
        for team in teams.get(str(person), [""])
    ]


def planning_away(
    db: Session, tenant_id: UUID, people: Sequence[UUID], first: date, last: date
) -> set[tuple[UUID, date]]:
    """Who is away on which day, from the rota and approved leave. No reason."""
    zone = company_zone(db, tenant_id)
    begin = datetime.combine(first, time.min, zone)
    end = datetime.combine(last + timedelta(days=1), time.min, zone)
    by_reference = {str(person): person for person in people}
    found: set[tuple[UUID, date]] = set()
    for row in db.scalars(
        select(WorkforceAvailability).where(
            WorkforceAvailability.tenant_id == tenant_id,
            WorkforceAvailability.worker_reference.in_(by_reference),
            WorkforceAvailability.available.is_(False),
            WorkforceAvailability.withdrawn_at.is_(None),
            WorkforceAvailability.starts_at < end,
            WorkforceAvailability.ends_at > begin,
        )
    ):
        day = max(row.starts_at, begin).astimezone(zone).date()
        until = (min(row.ends_at, end) - timedelta(microseconds=1)).astimezone(zone)
        while day <= until.date():
            found.add((by_reference[row.worker_reference], day))
            day += timedelta(days=1)
    return found


def _leads(db: Session, tenant_id: UUID, viewer: UUID, person: UUID) -> bool:
    return bool(
        db.scalar(
            select(func.count())
            .select_from(TeamMembership)
            .join(WorkforceTeam, WorkforceTeam.id == TeamMembership.team_id)
            .where(
                TeamMembership.tenant_id == tenant_id,
                TeamMembership.worker_reference == str(person),
                TeamMembership.active.is_(True),
                WorkforceTeam.lead_reference == str(viewer),
                WorkforceTeam.active.is_(True),
            )
        )
    )


def install() -> None:
    bind_leads(_leads)
    bind_pictures(_pictures)
    bind_carried(_Carried())
    bind_crew(_Crew())
    bind_stock(STOCK_USE)
    bind_order_of_line(_order_of_line)
    bind_planner(choose)


__all__ = ["install", "planning_away", "planning_people"]
