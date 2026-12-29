"""A technician on a visit says what is wrong with the customer's place. Runs
exactly when customers and work orders both run.

While the visit is running a request stands open for the one person on it; it
goes when the visit ends. Off until an administrator switches it on. What they
say waits for a person (the technician's setting).
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_customers import (
    HANGS_POINT,
    VISIT_GATE_POINT,
    PlaceHangs,
    close_place_requests,
    open_place_request,
    party_of,
)
from dotmac_kernel.contributions import Contribution, Follower, Partner, link_on
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy.orm import Session

from dotmac_work_orders.lifecycle import TERMINAL_STATUSES, Status
from dotmac_work_orders.models import WorkOrder

CODE: Final = "customers_visit_places"
ON: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("customers_visit_places"),
    key="place_from_visits",
    value_type=SettingValueType.boolean,
    default=False,
    label="Technicians may say during a visit what is wrong with a place",
    description="A request stands open for the person on a running visit.",
)
register_specs([ON])

_RUNNING: Final = (Status.IN_PROGRESS.value, Status.PAUSED.value)
_ENDED: Final = tuple(status.value for status in TERMINAL_STATUSES)


def _visit(db: Session, tenant_id: UUID, visit_id: Any) -> WorkOrder | None:
    row = db.get(WorkOrder, visit_id) if visit_id else None
    return None if row is None or row.tenant_id != tenant_id else row


def _person_on(visit: WorkOrder) -> UUID | None:
    return visit.installer_id or visit.current_assignee_id


def open_request(ctx: Any, model: type, code: str, record_id: UUID, key: Any) -> None:
    if model is not WorkOrder:
        return
    visit = _visit(ctx.db, ctx.tenant_id, record_id)
    if visit is None or visit.status not in _RUNNING or visit.customer_id is None:
        return
    person = _person_on(visit)
    if person is None:
        return
    open_place_request(
        ctx.db,
        ctx.tenant_id,
        party_id=visit.customer_id,
        visit_id=visit.id,
        reference=visit.public_id,
        holder=person,
    )


def close_requests(ctx: Any, model: type, code: str, record_id: UUID, key: Any) -> None:
    """Runs also while the link is off: nothing stays open after its visit, or
    with somebody the visit is no longer with."""
    if model is not WorkOrder:
        return
    visit = _visit(ctx.db, ctx.tenant_id, record_id)
    if visit is None:
        return
    keep = None if visit.status in _ENDED else _person_on(visit)
    close_place_requests(ctx.db, ctx.tenant_id, visit.id, keep_holder=keep)


def may_say(db: Session, tenant_id: UUID, visit_id: UUID, person_id: UUID) -> bool:
    """Asked at the press: switched on, the visit still running and this person
    still the one on it."""
    if not link_on(db, tenant_id, CODE):
        return False
    visit = _visit(db, tenant_id, visit_id)
    return (
        visit is not None
        and visit.status in _RUNNING
        and _person_on(visit) == person_id
    )


def _open_visits(
    db: Session, tenant_id: UUID, account_id: UUID, address_id: UUID
) -> list[str]:
    party = party_of(db, tenant_id, account_id)
    if party is None:
        return []
    visits = db.execute(
        sa.select(WorkOrder.public_id, WorkOrder.address)
        .where(
            WorkOrder.tenant_id == tenant_id,
            WorkOrder.customer_id == party,
            WorkOrder.active.is_(True),
            WorkOrder.status.not_in(_ENDED),
        )
        .order_by(WorkOrder.public_id)
    )
    # a visit holds its address as text only: every open one of this customer is
    # named, each with where it goes
    return [
        f"Open visit of this customer {number}" + (f" at {where}" if where else "")
        for number, where in visits
    ]


_TITLE: Final = T("customers.visit_places", "Places said on visits")

module = ModuleManifest(
    code=CODE,
    version="0.1.0a1",
    core=False,
    joins=("customers", "work_orders"),
    job_package="dotmac_work_orders",
    effects=("gives_access",),
    switch=ON,
    setting_domains=("customers_visit_places",),
    followers=(
        Follower(
            "action",
            open_request,
            held_because="it only opens a request; off, none is opened",
        ),
        Follower("action", close_requests, even_off=True),
    ),
    contributions=(
        Contribution(VISIT_GATE_POINT, Partner(CODE, may_say)),
        Contribution(
            HANGS_POINT,
            Partner(CODE, PlaceHangs("visits", "work_orders.visit.read", _open_visits)),
        ),
    ),
    words=(_TITLE,),
    settings_pages=(
        SettingsPageSpec(
            code="customers.visit_places",
            title=_TITLE,
            group="customers",
            fields=(
                SettingsField(
                    "customers_visit_places", ON.key, "switch", section="visits"
                ),
            ),
            sections=(SettingsSection("visits", _TITLE),),
            search=("visit", "place"),
            read="customers.settings.read",
            manage="customers.settings.manage",
        ),
    ),
)

__all__ = ["CODE", "ON", "close_requests", "may_say", "module", "open_request"]
