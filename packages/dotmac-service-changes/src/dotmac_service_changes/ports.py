"""What a change needs from others, asked at two points: whoever keeps services
and whoever keeps plans each answer about their own. With nobody at the first,
nothing can be asked for; with nobody at the second, a plan can't be changed."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.contributions import (
    ContributionError,
    active_contributions,
    link_on,
)
from sqlalchemy.orm import Session

#: Their entries' targets are a :class:`ServicesSide` and a :class:`PlansSide`.
SERVICES_SIDE: Final = "service_changes.services"
PLANS_SIDE: Final = "service_changes.plans"


@dataclass(frozen=True, slots=True)
class Quote:
    #: What is charged or credited now and from the next period, in words.
    said: str
    #: The day it starts.
    starts_at: datetime


class ServicesSide(Protocol):
    def service_of(
        self, db: Session, tenant_id: UUID, customer_id: UUID, said: str
    ) -> tuple[UUID, str] | None:
        """``(service, its name)`` of the customer's service of that number or
        name; with nothing said, their only one."""
        ...

    def own_services(
        self, db: Session, tenant_id: UUID, accounts: Any
    ) -> list[tuple[UUID, str]]:
        """``(service, name)`` of the running services of those accounts."""
        ...

    def own_places(
        self, db: Session, tenant_id: UUID, accounts: Any
    ) -> list[tuple[str, str]]:
        """``(address, words and coverage)`` of those accounts."""
        ...

    def subscription_of(
        self, db: Session, tenant_id: UUID, service_id: UUID
    ) -> UUID | None: ...

    def charged_elsewhere(
        self, db: Session, tenant_id: UUID, service_id: UUID, *, hold: bool = False
    ) -> bool:
        """Whether another system charges the service: then no fee is charged
        here. ``hold``: its subscription is held until the save, so no handover
        comes between the answer and what is written."""
        ...

    def hold_subscription(self, db: Session, tenant_id: UUID, service_id: UUID) -> None:
        """Hold its subscription until the save, before any request of the
        service is locked."""
        ...

    def owner_of(self, db: Session, tenant_id: UUID, service_id: UUID) -> UUID | None:
        """Whose the service is now."""
        ...

    def held_because(self, db: Session, tenant_id: UUID, service_id: UUID) -> str:
        """Why nothing may be carried out yet, or ""."""
        ...

    def is_at(
        self, db: Session, tenant_id: UUID, service_id: UUID, address_id: str
    ) -> bool: ...

    def hold(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        holder: UUID,
        new_site: UUID,
    ) -> str:
        """Set aside the address the service will have at the new place."""
        ...

    def free(self, db: Session, tenant_id: UUID, holder: UUID) -> None: ...

    def people(self, db: Session, tenant_id: UUID, customer_id: UUID) -> list[UUID]: ...

    def label_of(self, db: Session, tenant_id: UUID, service_id: UUID) -> str: ...

    def connection(
        self, db: Session, tenant_id: UUID, service_id: UUID
    ) -> tuple[str | None, int | None]:
        """``(device, VLAN)`` the service has now."""
        ...

    def sites(self, db: Session, tenant_id: UUID) -> list[tuple[str, str]]: ...

    def address_after(
        self, db: Session, tenant_id: UUID, service_id: UUID, new_site: UUID | None
    ) -> str | None:
        """What becomes of the fixed address, "" where none is held, None where
        the new place's network has to be said."""
        ...

    def places(self, db: Session, tenant_id: UUID, words: str) -> list[tuple[str, str]]:
        """``(address, customer, words and coverage)`` matching the words."""
        ...

    def place_label(
        self, db: Session, tenant_id: UUID, address_id: str
    ) -> str | None: ...

    def place_of(
        self, db: Session, tenant_id: UUID, customer_id: UUID, address_id: str
    ) -> str | None:
        """The address as written, or None where it isn't that customer's."""
        ...

    def move(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        *,
        address: str,
        new_site: UUID | None = None,
        confirmed_at: datetime,
        was_device: str | None = None,
        was_vlan: int | None = None,
        old_device: str | None = None,
        holder: UUID | None = None,
        actor_ref: str,
        now: datetime,
    ) -> str:
        """Put the service at the new address, or say what it waits for."""
        ...


class PlansSide(Protocol):
    def quote(
        self,
        db: Session,
        tenant_id: UUID,
        subscription_id: UUID | None,
        *,
        plan_code: str | None,
        now: datetime,
        at_once: bool,
        words: Callable[..., str],
    ) -> tuple[str, datetime] | None:
        """``(what is charged or credited, the day it starts)``, without tax;
        ``None``: that change can't be made. With no plan asked, only the day
        counts."""
        ...

    def person(
        self,
        db: Session,
        tenant_id: UUID,
        subscription_id: UUID | None,
        money: str,
    ) -> str:
        """Why a change the customer asks for is decided by staff even where
        sending one beyond a limit is off, else "": an agreed price, or money
        still to pay as ``money`` counts it: overdue, any or never."""
        ...

    def limit(
        self,
        db: Session,
        tenant_id: UUID,
        subscription_id: UUID | None,
        plan_code: str,
    ) -> str:
        """The limit of the portal this change goes beyond, or "". A customer is
        refused; staff may go on with a reason."""
        ...

    def offered(
        self, db: Session, tenant_id: UUID, subscription_id: UUID
    ) -> list[tuple[str, str]]:
        """``(plan code, name)`` of the plans the customer may choose, other
        than the one held. Whether each can be changed to is asked of ``quote``
        and ``limit``."""
        ...

    def closed(
        self, db: Session, tenant_id: UUID, subscription_id: UUID, plan_code: str
    ) -> str:
        """Why the customer may not choose that plan, else ""."""
        ...

    def can_change(self) -> bool: ...

    def lapsed(self, db: Session, tenant_id: UUID, request_id: UUID) -> bool:
        """The difference was not paid in time: the change will not be made."""
        ...

    def change(
        self,
        db: Session,
        tenant_id: UUID,
        request_id: UUID,
        *,
        subscription_id: UUID | None,
        plan_code: str,
        confirmed_at: datetime,
        actor_ref: str,
        now: datetime,
        reason: str = "",
    ) -> str:
        """Change the plan, or say where it stands. Asked again with the same
        request it charges nothing twice."""
        ...


#: Its entry is an :class:`AddOnsSide`, given by a link with a switch.
ADD_ONS_POINT: Final = "service_changes.add_ons"
ADD_ONS_LINK: Final = "service_changes_add_ons"


class AddOnsSide(Protocol):
    def offered(
        self, db: Session, tenant_id: UUID, subscription_id: UUID, now: datetime
    ) -> list[tuple[str, str]]:
        """``(plan code, name)`` of the add-ons the customer may add."""
        ...

    def quote(
        self,
        db: Session,
        tenant_id: UUID,
        subscription_id: UUID,
        code: str,
        now: datetime,
    ) -> str | None:
        """Its price and first day in words; None: it can't be added."""
        ...

    def add(
        self,
        db: Session,
        tenant_id: UUID,
        request_id: UUID,
        subscription_id: UUID | None,
        code: str,
        *,
        agreed: str,
        actor_ref: str,
        now: datetime,
    ) -> str:
        """Add it, or say what it waits for. Never at another price or day than
        ``agreed``."""
        ...


def add_ons_side(db: Session, tenant_id: UUID) -> AddOnsSide | None:
    """Only while the link's switch is on."""
    if not link_on(db, tenant_id, ADD_ONS_LINK):
        return None
    return _partner(ADD_ONS_POINT)  # type: ignore[return-value]


def _partner(point: str) -> object | None:
    try:
        entries = active_contributions(point)
    except ContributionError:
        return None
    return entries[0].target if entries else None  # type: ignore[attr-defined]


def services_side() -> ServicesSide | None:
    return _partner(SERVICES_SIDE)  # type: ignore[return-value]


#: Who keeps customers' addresses: ``target(db, tenant_id, customer_id,
#: area_id=, street=, actor=) -> (address id, words)``.
ADDRESSES_POINT: Final = "service_changes.addresses"


def address_keeper() -> Any:
    return _partner(ADDRESSES_POINT)


#: ``Partner`` of ``(db, tenant_id, address_id, area_id) -> (reachable, reason)
#: | None``, reachable "yes", "no" or "unknown"; ``None``: nobody has an opinion.
COVERAGE_POINT: Final = "service_changes.coverage"


def coverage(
    db: Session, tenant_id: UUID, address_id: UUID | None, area_id: str | None
) -> str | None:
    """What is said of a new address, as it is kept; ``None``: nobody asked."""
    asker: Any = _partner(COVERAGE_POINT)
    if asker is None:
        return None
    said = asker(db, tenant_id, address_id, area_id)
    if said is None:
        return None
    reachable, reason = said
    return (reachable if reachable == "yes" else f"{reachable}: {reason}")[:255]


def plans_side() -> PlansSide | None:
    return _partner(PLANS_SIDE)  # type: ignore[return-value]


__all__ = [
    "ADD_ONS_LINK",
    "COVERAGE_POINT",
    "ADD_ONS_POINT",
    "PLANS_SIDE",
    "SERVICES_SIDE",
    "AddOnsSide",
    "PlansSide",
    "Quote",
    "ServicesSide",
    "add_ons_side",
    "plans_side",
    "services_side",
]


#: ``(db, tenant_id, request_id)``: the visit for this move failed for good and
#: no other is open. Whoever keeps visits answers; unbound, nothing has.
_VISIT_FAILED: list[Callable[[Session, UUID, UUID], bool]] = []


def bind_visit_failed(port: Callable[[Session, UUID, UUID], bool] | None) -> None:
    _VISIT_FAILED[:] = [] if port is None else [port]


def visit_failed(db: Session, tenant_id: UUID, request_id: UUID) -> bool:
    return bool(_VISIT_FAILED) and _VISIT_FAILED[0](db, tenant_id, request_id)


#: ``(db, row, what, when)``: something happened that somebody is told of.
_TELL: list[Callable[[Session, Any, str, datetime | None], None]] = []


def bind_tell(
    port: Callable[[Session, Any, str, datetime | None], None] | None,
) -> None:
    _TELL[:] = [] if port is None else [port]


def tell(db: Session, row: Any, what: str, when: datetime | None = None) -> None:
    if _TELL:
        _TELL[0](db, row, what, when)


#: ``(db, row, now) -> problem``: the visit of an agreed move, filled in.
#: Unbound, there are no visits and "Installed on" completes a move.
_VISITS: list[Callable[[Session, Any, datetime], str]] = []


def bind_visit_maker(port: Callable[[Session, Any, datetime], str] | None) -> None:
    _VISITS[:] = [] if port is None else [port]


def visit_maker() -> Callable[[Session, Any, datetime], str] | None:
    return _VISITS[0] if _VISITS else None
