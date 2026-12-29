"""What this module needs from others. The application binds it when composed;
unbound, the action that needs it is refused and nothing is guessed."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from functools import partial
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.contributions import (
    ContributionError,
    Partner,
    active_contributions,
    followers,
    link_on,
    partner,
)
from dotmac_kernel.lists import ListContext
from sqlalchemy import event, func, inspect, select
from sqlalchemy.orm import Session

from dotmac_services.contracts import Conflict, SubscriptionFacts
from dotmac_services.models import ServiceFormerHolder, ServiceInstance


class Subscriptions(Protocol):
    def facts(
        self, db: Session, tenant_id: UUID, subscription_id: UUID
    ) -> SubscriptionFacts | None: ...

    def hold(self, db: Session, tenant_id: UUID, subscription_id: UUID) -> None:
        """Hold it until the save; a handover of it waits, and what is read of
        it afterwards is as it now stands."""
        ...

    def on_account(
        self, db: Session, tenant_id: UUID, billing_account_id: UUID
    ) -> tuple[UUID, ...]:
        """The subscriptions that account pays."""
        ...

    def find(self, db: Session, tenant_id: UUID, words: str) -> tuple[UUID, ...]:
        """Running subscriptions by number or description, for a search box."""
        ...

    def end(self, ctx: ListContext, subscription_id: UUID, reason: str) -> None:
        """End it by its own command, under the asker's own right."""
        ...

    def without_service(self, db: Session, tenant_id: UUID) -> tuple[UUID, ...]:
        """The subscriptions to a plan that gives a service, not ended. Those
        that already had one are left out here or by the run."""
        ...

    def running_already(
        self, db: Session, tenant_id: UUID
    ) -> tuple[tuple[UUID, datetime], ...]:
        """Of those loaded as running when the company moved in: each not ended
        whose plan gives a service, with the moment it has run since."""
        ...


#: Who keeps subscriptions, and who keeps logins, where those modules are
#: composed. Nothing is wired by the application.
SUBSCRIPTIONS_POINT: Final = "services.subscriptions"
LOGINS_POINT: Final = "services.logins"
#: Who stops an account for what it owes, where that is composed.
ACCOUNT_STOP_POINT: Final = "services.account_stop"


class AccountStop(Protocol):
    def standing(
        self,
        db: Session,
        tenant_id: UUID,
        billing_account_id: UUID,
        *,
        keep: bool = False,
    ) -> int | None:
        """The version of the account's stop for money; ``None``: not stopped.
        ``keep``: the save goes on to write on the strength of it, so the stop
        can't be lifted before it ends. A page only reads: it keeps nothing."""
        ...

    def ended(
        self, db: Session, tenant_id: UUID, billing_account_id: UUID
    ) -> int | None:
        """The version of the saying that the account is not stopped; ``None``:
        it is stopped, or nothing was ever said."""
        ...


#: Followers, not the point above: what takes a login back also happens while
#: its module is switched off (``even_off``).
#: ``(db, tenant_id, service_refs)``: these services have ended.
LOGIN_ENDED: Final = "services.login_ended"
#: ``(db, tenant_id, service_ref)``: the service belongs to somebody else now.
LOGIN_HANDED_OVER: Final = "services.login_handed_over"
#: ``(db, tenant_id, {service_ref: moment}) -> (older, undated)``: of these, the
#: services whose password is older than the moment, and those with no date.
LOGINS_OLDER: Final = "services.logins_older"


class Logins(Protocol):
    def made(
        self,
        db: Session,
        tenant_id: UUID,
        *,
        service_ref: str,
        number: str,
        kind: str,
        customer_id: UUID,
        former_refs: Sequence[str],
    ) -> None:
        """A new service: the login of one of the customer's ended services
        comes back, else a new one is drafted."""
        ...

    def lacking(
        self, db: Session, tenant_id: UUID, service_ref: str, kind: str
    ) -> bool:
        """Whether ``made`` would give this service a login."""
        ...

    def end_sessions(self, db: Session, tenant_id: UUID, service_ref: str) -> None:
        """What the former holder has signed in on it is to end."""
        ...


def _partner(point: str) -> Any:
    try:
        entries = active_contributions(point)
    except ContributionError:
        return None
    return next((e.target for e in entries if isinstance(e, Partner)), None)


def account_stop() -> AccountStop | None:
    found: AccountStop | None = _partner(ACCOUNT_STOP_POINT)
    return found


def logins() -> Logins | None:
    found: Logins | None = _partner(LOGINS_POINT)
    return found


#: What other modules owe a service that goes to another customer. An entry's
#: target has ``preview(ctx, service_id, subscription_id)`` (rows), ``told(...)``
#: (words for the former customer) and ``carry(..., new_customer, key=)``.
HAND_OVER_POINT: Final = "services.hand_over"

#: What to expect for services waiting for somebody: ``target(db, tenant_id,
#: {service id: the references that name it}) -> {service id: words}``.
EXPECTED_POINT: Final = "services.expected"


def expected(
    db: Session, tenant_id: UUID, refs: dict[UUID, list[str]]
) -> dict[UUID, str]:
    found = _partner(EXPECTED_POINT)
    return {} if found is None else dict(found(db, tenant_id, refs))


#: ``waiting(db, tenant_id, refs, of_line) -> [words]``: the visits and project
#: steps still expected for a service named by one of ``refs`` (its own id and
#: its subscription's); ``of_line(line_id)`` is the reference a sold line made.
EXPECTED_WORK_POINT: Final = "services.expected_work"


def expected_work(db: Session, tenant_id: UUID, refs: list[str]) -> list[str]:
    try:
        entries = active_contributions(EXPECTED_WORK_POINT)
    except ContributionError:
        return []
    of_line = partial(service_of_line, db, tenant_id)
    return [
        said
        for entry in entries
        if isinstance(entry, Partner)
        for said in entry.target.waiting(  # type: ignore[attr-defined]
            db, tenant_id, refs, of_line
        )
    ]


#: ``target(db, tenant_id, subscription_id, now) -> (words, ...)``: what
#: "Installation finished" does to billing.
START_SAYS_POINT: Final = "services.start_says"


def start_says(
    db: Session, tenant_id: UUID, subscription_id: UUID, now: datetime
) -> tuple[str, ...]:
    found = _partner(START_SAYS_POINT)
    return () if found is None else found(db, tenant_id, subscription_id, now)


#: ``target(db, tenant_id, {service id: references}, {service id: until}) ->
#: {service id: days waiting for the customer}``.
WAITED_POINT: Final = "services.waited"

#: ``ready(db, tenant_id, since) -> [(service reference, when)]``: the finished
#: installations, read again by the daily catch-up.
INSTALLATIONS_POINT: Final = "services.installations"
#: The same, of a project's marked step, naming the sold line.
PROJECT_INSTALLATIONS_POINT: Final = "services.project_installations"
#: Where each account's hold for non-payment stands: read again by the daily
#: run, for what was said while services was off.
ACCOUNT_HOLDS_POINT: Final = "services.account_holds"


def waited(
    db: Session,
    tenant_id: UUID,
    refs: dict[UUID, list[str]],
    until: dict[UUID, Any],
) -> dict[UUID, float] | None:
    """``None``: nobody measures waiting here."""
    found = _partner(WAITED_POINT)
    return None if found is None else dict(found(db, tenant_id, refs, until))


class NetworkRoad(Protocol):
    def want(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        *,
        on: bool,
        actor_ref: str,
        now: datetime,
    ) -> str:
        """Say what the network should have. Saying the same again changes
        nothing. Returns "" when said, else why it could not be."""
        ...

    def hold(self, db: Session, tenant_id: UUID, service_id: UUID, *, on: bool) -> str:
        """Why the network is told nothing at all, or "" where it is told. While
        it isn't, a change that waits is noted for the customer."""
        ...

    def stopped(self, db: Session, tenant_id: UUID, service_id: UUID) -> bool:
        """Whether the network still holds it off, by what it last took."""
        ...

    def session_by_hand(self, db: Session, tenant_id: UUID, service_id: UUID) -> bool:
        """Whether it is switched off and a session of it stays that nothing
        here can see or end."""
        ...

    def seen_off_since(
        self, db: Session, tenant_id: UUID, service_id: UUID, moment: datetime
    ) -> bool:
        """Whether a look made after ``moment`` found its device off."""
        ...

    def follow(self, db: Session, tenant_id: UUID, service_id: UUID) -> str:
        """Plan the change of a wish once the device was looked at, and answer
        how what the network has differs from it ("" when it matches or isn't
        known). Never repairs what nobody wished."""
        ...


_SUBSCRIPTIONS: list[Subscriptions] = []
_NETWORK: list[NetworkRoad] = []


#: ``(db, tenant_id, subscription_id, asked_on) -> the contract's last day``.
_CONTRACT_DAY: list[Callable[[Session, UUID, UUID, date], date | None]] = []


def bind_contract_day(
    port: Callable[[Session, UUID, UUID, date], date | None] | None,
) -> None:
    _CONTRACT_DAY[:] = [] if port is None else [port]


def contract_day(
    db: Session, tenant_id: UUID, subscription_id: UUID, asked_on: date
) -> date | None:
    if not _CONTRACT_DAY:
        return None
    return _CONTRACT_DAY[0](db, tenant_id, subscription_id, asked_on)


#: ``(db, service, old_serial, new_serial_or_None)``: a device is off a running
#: service; the application sees to getting it back.
_DEVICE_OFF: list[Callable[[Session, ServiceInstance, str, str | None], None]] = []


def bind_device_off(
    port: Callable[[Session, ServiceInstance, str, str | None], None] | None,
) -> None:
    _DEVICE_OFF[:] = [] if port is None else [port]


#: One link gives each, where devices run.
DEVICE_OFF_POINT: Final = "services.device_off"
LEFT_BEHIND_POINT: Final = "services.left_behind"
FETCHED_POINT: Final = "services.device_fetched"


def device_off(
    db: Session, service: ServiceInstance, old: str, new: str | None
) -> None:
    told = _DEVICE_OFF[0] if _DEVICE_OFF else _partner(DEVICE_OFF_POINT)
    if told is not None:
        told(db, service, old, new)


#: ``(db, service, device_ref)``: a visit is drafted to fetch it.
COLLECT_POINT: Final = "services.collect"


#: ``(db, tenant_id, device_ref)``: it is back, nothing is left to fetch.
UNCOLLECT_POINT: Final = "services.uncollect"


def uncollect(db: Session, tenant_id: UUID, device_ref: str) -> None:
    drop = _partner(UNCOLLECT_POINT)
    if drop is not None:
        drop(db, tenant_id, device_ref)


def collect(db: Session, service: ServiceInstance, device_ref: str) -> None:
    """Nothing where visits don't run: a person sees the device as still out."""
    draft = _partner(COLLECT_POINT)
    if draft is not None:
        draft(db, service, device_ref)


#: One Partner: ``(db, tenant_id, subscription_id, now, *, amounts) -> str``,
#: what the customer reads before their service renews, with amounts only for
#: who is allowed money. Behind its link's switch.
RENEWAL_POINT: Final = "services.renewal_said"
RENEWAL_LINK: Final = "subscriptions_renewal_line"


def renewal_said(
    db: Session, tenant_id: UUID, subscription_id: UUID, *, amounts: bool = False
) -> str:
    if not link_on(db, tenant_id, RENEWAL_LINK):
        return ""
    found: Any = _partner(RENEWAL_POINT)
    if found is None:
        return ""
    now = datetime.now(UTC)
    return str(found(db, tenant_id, subscription_id, now, amounts=amounts))


#: ``(db, service, serial) -> bool``: the device is not ours, sold to the
#: customer or their own. Unbound: it is ours.
_THEIRS: list[Callable[[Session, ServiceInstance, str], bool]] = []


def bind_device_theirs(
    port: Callable[[Session, ServiceInstance, str], bool] | None,
) -> None:
    _THEIRS[:] = [] if port is None else [port]


def device_theirs(db: Session, service: ServiceInstance, serial: str) -> bool:
    return bool(_THEIRS) and _THEIRS[0](db, service, serial)


#: ``(db, tenant_id, since_before, since_after) ->
#: [(service_id, serial, left with the customer)]``: devices of ours taken off
#: a running service, not received and not fetched.
TakenOff = Callable[[Session, UUID, datetime, datetime], list[tuple[str, str, bool]]]
_TAKEN_OFF: list[TakenOff] = []


def bind_taken_off(port: TakenOff | None) -> None:
    _TAKEN_OFF[:] = [] if port is None else [port]


def taken_off(
    db: Session, tenant_id: UUID, since_before: datetime, since_after: datetime
) -> list[tuple[str, str, bool]]:
    if not _TAKEN_OFF:
        return []
    return _TAKEN_OFF[0](db, tenant_id, since_before, since_after)


def bind_subscriptions(port: Subscriptions | None) -> None:
    _SUBSCRIPTIONS[:] = [] if port is None else [port]


def bind_network(port: NetworkRoad | None) -> None:
    _NETWORK[:] = [] if port is None else [port]


def subscribed() -> bool:
    """Whether subscriptions are kept here: without them the runs leave out what
    needs one."""
    try:
        subscriptions()
    except Conflict:
        return False
    return True


def subscriptions() -> Subscriptions:
    if _SUBSCRIPTIONS:
        return _SUBSCRIPTIONS[0]
    found: Subscriptions | None = _partner(SUBSCRIPTIONS_POINT)
    if found is None:
        raise Conflict("subscriptions are not set up here")
    return found


#: One link gives it, where the network's modules run.
NETWORK_POINT: Final = "services.network"
#: Target: ``plan(db, tenant_id, subscription_id)`` and ``committed(...)``, each
#: ``(down_kbps, up_kbps) | None``.
SPEEDS_POINT: Final = "services.plan_speeds"


def network() -> NetworkRoad | None:
    if _NETWORK:
        return _NETWORK[0]
    found: NetworkRoad | None = _partner(NETWORK_POINT)
    return found


def plan_speeds(
    db: Session, tenant_id: UUID, subscription_id: UUID
) -> tuple[int, int] | None:
    found = _partner(SPEEDS_POINT)
    return None if found is None else found.plan(db, tenant_id, subscription_id)


def committed_speeds(
    db: Session, tenant_id: UUID, subscription_id: UUID
) -> tuple[int, int] | None:
    found = _partner(SPEEDS_POINT)
    return None if found is None else found.committed(db, tenant_id, subscription_id)


__all__ = [
    "LINE_SERVICE_POINT",
    "START_POINT",
    "AddressRefused",
    "Addresses",
    "NetworkRoad",
    "ServiceOfLine",
    "Subscriptions",
    "addresses",
    "bind_addresses",
    "bind_charging_told",
    "bind_holder_changed",
    "bind_network",
    "bind_people",
    "bind_subscriptions",
    "network",
    "people_of",
    "service_of_line",
    "starter",
    "subscriptions",
]


class AddressRefused(Exception):
    """No address was given or taken back."""


class Addresses(Protocol):
    """Fixed addresses, kept by whoever allocates them; the service keeps a copy
    of its own to show."""

    def ranges(self, db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
        """``(range, name)`` a service's address may come from."""
        ...

    def give(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        customer_id: UUID | None,
        range_id: UUID,
    ) -> str:
        """The next free address of the range, or the one the service already
        holds. Raises :class:`AddressRefused`."""
        ...

    def prefix_ranges(self, db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
        """``(range, name)`` a service's IPv6 range may be delegated from."""
        ...

    def give_prefix(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        customer_id: UUID | None,
        range_id: UUID,
    ) -> str:
        """Delegate a range, or answer the one already delegated. Raises
        :class:`AddressRefused`."""
        ...

    def release(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        reason: str,
        *,
        keep_left: bool = False,
    ) -> None:
        """Take back what the service holds. ``keep_left``: what a move left
        behind stays until its days are over."""
        ...

    def site_name(self, db: Session, tenant_id: UUID, site: UUID) -> str | None: ...

    def routes_of(
        self, db: Session, service: ServiceInstance
    ) -> tuple[tuple[str, int], ...]:
        """``(block, metric)`` routed to the service beside its address."""
        ...

    def of_service(
        self, db: Session, tenant_id: UUID, service_id: UUID
    ) -> tuple[str | None, str | None]:
        """``(address, IPv6 range)`` the service holds."""
        ...

    def sites(self, db: Session, tenant_id: UUID) -> Sequence[tuple[str, str]]:
        """``(site, words)`` of where customer address ranges are served."""
        ...

    def after_move(
        self, db: Session, tenant_id: UUID, service_id: UUID, new_site: UUID | None
    ) -> str | None:
        """ "" where none is held; None where a site has to be said; else what
        will happen to what is held."""
        ...

    def hold(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        holder: UUID,
        new_site: UUID,
    ) -> str:
        """Set aside the new place's address for ``holder`` (the move's own id),
        where the service's fixed address can't go with it. A problem is said."""
        ...

    def held_by(self, db: Session, tenant_id: UUID, holder: UUID) -> str | None: ...

    def free(self, db: Session, tenant_id: UUID, holder: UUID) -> None: ...

    def relocate(
        self,
        db: Session,
        tenant_id: UUID,
        service_id: UUID,
        customer_id: UUID | None,
        new_site: UUID,
        holder: UUID | None = None,
    ) -> str:
        """Keep what the new site serves; release the rest and give new. A
        problem is said and nothing is changed."""
        ...

    def free_left(
        self, db: Session, tenant_id: UUID, service_id: UUID, now: datetime
    ) -> None:
        """Free what a move left behind, once its days are over."""
        ...


_ADDRESSES: list[Addresses] = []
_PEOPLE: list[Callable[[Session, UUID, UUID], Sequence[UUID]]] = []


def bind_addresses(port: Addresses | None) -> None:
    _ADDRESSES[:] = [] if port is None else [port]


#: One link gives it, where addresses run.
ADDRESSES_POINT: Final = "services.addresses"


def addresses() -> Addresses | None:
    if _ADDRESSES:
        return _ADDRESSES[0]
    found: Addresses | None = _partner(ADDRESSES_POINT)
    return found


#: ``(db, tenant_id, site) -> name | None``.
SITE_NAMES_POINT: Final = "services.site_names"


def site_name(db: Session, tenant_id: UUID, site: UUID) -> str | None:
    found = _partner(SITE_NAMES_POINT)
    return None if found is None else found(db, tenant_id, site)


#: ``(db, tenant_id, request_id) -> datetime | None``: a move's address is held
#: until then.
HOLD_UNTIL_POINT: Final = "services.hold_until"


def hold_until(db: Session, tenant_id: UUID, request_id: UUID) -> datetime | None:
    found = _partner(HOLD_UNTIL_POINT)
    return None if found is None else found(db, tenant_id, request_id)


def bind_people(
    people: Callable[[Session, UUID, UUID], Sequence[UUID]] | None,
) -> None:
    """``people(db, tenant_id, customer_id)``: the parties to tell."""
    _PEOPLE[:] = [] if people is None else [people]


def people_of(db: Session, tenant_id: UUID, customer_id: UUID) -> list[UUID]:
    return list(_PEOPLE[0](db, tenant_id, customer_id)) if _PEOPLE else []


_FETCHED: list[Callable[[Session, ServiceInstance], bool]] = []


def bind_device_fetched(
    fetched: Callable[[Session, ServiceInstance], bool] | None,
) -> None:
    """``fetched(db, service)``: a visit has already brought its device back."""
    _FETCHED[:] = [] if fetched is None else [fetched]


#: ``(db, service)``: a finished visit brought its device back.
COLLECTED_POINT: Final = "services.collection_done"


def device_fetched(db: Session, service: ServiceInstance) -> bool:
    visit = _partner(COLLECTED_POINT)
    if visit is not None and visit(db, service):
        return True
    received = _FETCHED[0] if _FETCHED else _partner(FETCHED_POINT)
    return received is not None and received(db, service)


class ReportOrder(Protocol):
    """How a source's report stands to what is held: ``apply``, ``same``,
    ``stale`` or ``conflict``. The rule is the access policy's; the application
    binds it, and without it no report is taken."""

    def __call__(
        self, seen: int | None, currently: bool, version: int, active: bool
    ) -> str: ...


_ORDER: list[ReportOrder] = []


def bind_report_order(rule: ReportOrder | None) -> None:
    _ORDER[:] = [] if rule is None else [rule]


def report_order() -> ReportOrder:
    if not _ORDER:
        raise Conflict("no ordering rule is bound: the report is not taken")
    return _ORDER[0]


#: ``(db, tenant_id, order_line_id)``: the service, or the subscription that has
#: none yet, made from a sold line.
ServiceOfLine = Callable[[Session, UUID, UUID], "UUID | None"]
#: One link gives it, where sales and subscriptions run.
LINE_SERVICE_POINT: Final = "services.line_services"


def service_of_line(db: Session, tenant_id: UUID, line_id: UUID) -> UUID | None:
    """None: nothing sells lines here, or the line names no service yet."""
    given = partner(LINE_SERVICE_POINT)
    return None if given is None else given(db, tenant_id, line_id)


#: ``(db, tenant_id, service_ref)``: the service now belongs to somebody else.
_HOLDER: list[Callable[[Session, UUID, str], None]] = []


def bind_holder_changed(port: Callable[[Session, UUID, str], None] | None) -> None:
    _HOLDER[:] = [] if port is None else [port]


def customer_at(
    db: Session, tenant_id: UUID, service_id: UUID, moment: datetime
) -> UUID | None:
    """Whose the service was then."""
    former = db.scalar(
        select(ServiceFormerHolder.customer_id)
        .where(
            ServiceFormerHolder.tenant_id == tenant_id,
            ServiceFormerHolder.service_id == service_id,
            ServiceFormerHolder.until > moment,
        )
        .order_by(ServiceFormerHolder.until)
        .limit(1)
    )
    if former is not None:
        return former
    return db.scalar(
        select(ServiceInstance.customer_id).where(
            ServiceInstance.tenant_id == tenant_id, ServiceInstance.id == service_id
        )
    )


def handed_over_at(
    db: Session, tenant_id: UUID, service_id: UUID, moment: datetime
) -> datetime | None:
    """The last time up to ``moment`` the service changed hands; None: never."""
    return db.scalar(
        select(func.max(ServiceFormerHolder.until)).where(
            ServiceFormerHolder.tenant_id == tenant_id,
            ServiceFormerHolder.service_id == service_id,
            ServiceFormerHolder.until <= moment,
        )
    )


@event.listens_for(Session, "before_flush")
def _say_new_holder(session: Session, context: object, instances: object) -> None:
    """Whatever road changes whose a service is, the former holder is kept and
    the change is said in the same save."""
    told = tuple(_HOLDER) or followers(LOGIN_HANDED_OVER)
    for row in tuple(session.dirty):
        if (
            isinstance(row, ServiceInstance)
            and inspect(row).attrs.customer_id.history.has_changes()
        ):
            with session.no_autoflush:
                # not written yet: the database still says who had it
                former = session.scalar(
                    select(ServiceInstance.customer_id).where(
                        ServiceInstance.id == row.id
                    )
                )
                if former is not None and former != row.customer_id:
                    session.add(
                        ServiceFormerHolder(
                            tenant_id=row.tenant_id,
                            service_id=row.id,
                            customer_id=former,
                            until=datetime.now(UTC),
                        )
                    )
                for call in told:
                    call(session, row.tenant_id, str(row.id))


#: ``(db, tenant_id, subscription_id, job, installed_at)``: installed then.
#: Whoever keeps subscriptions starts a plan that starts when installed, by its
#: own command and rules; where money comes first, nothing is done.
StartInstalled = Callable[[Session, UUID, UUID, str, datetime], None]
#: One link gives it, where subscriptions runs.
START_POINT: Final = "services.start_installed"


#: Whether whoever charges was told which plans start when installed. Unsaid,
#: it charges and starts them as any other, so the app says it is missing.
_CHARGING_TOLD: list[Callable[[], bool]] = []


def bind_charging_told(charging_told: Callable[[], bool] | None) -> None:
    _CHARGING_TOLD[:] = [] if charging_told is None else [charging_told]


def installed_plans_bound() -> bool:
    """The readiness check of the module that starts installed plans."""
    if starter() is None or not _CHARGING_TOLD or not _CHARGING_TOLD[0]():
        raise RuntimeError(
            "services: compose subscriptions and bind "
            "dotmac_subscriptions.charges.bind_installed_plans"
        )
    return True


def starter() -> StartInstalled | None:
    """None: nothing here keeps subscriptions, so nothing is started."""
    return partner(START_POINT)


class Places(Protocol):
    """The addresses a customer has, each with what is known about coverage."""

    def of_service(
        self, db: Session, tenant_id: UUID, service_id: UUID
    ) -> Sequence[tuple[str, str]]:
        """``(address, words and coverage)`` of the service's customer."""
        ...

    def words(
        self, db: Session, tenant_id: UUID, service_id: UUID, address_id: str
    ) -> str | None:
        """The address as written, or None where it isn't this customer's."""
        ...

    def of_customer(
        self, db: Session, tenant_id: UUID, customer_id: UUID, address_id: str
    ) -> str | None: ...

    def of_accounts(
        self, db: Session, tenant_id: UUID, accounts: Any
    ) -> Sequence[tuple[str, str]]:
        """``(address, words and coverage)`` of those customer accounts."""
        ...

    def search(
        self, db: Session, tenant_id: UUID, words: str
    ) -> Sequence[tuple[str, str]]:
        """``(address, customer and words with coverage)``, at most 50."""
        ...

    def label(self, db: Session, tenant_id: UUID, address_id: str) -> str | None: ...


_PLACES: list[Places] = []


def bind_places(port: Places | None) -> None:
    _PLACES[:] = [] if port is None else [port]


def places() -> Places | None:
    return _PLACES[0] if _PLACES else None


#: ``(db, tenant_id, service_id) -> (down_kbps, up_kbps) | None``. The one place
#: where a network policy can later say "this speed instead" of the plan's.
SpeedInstead = Callable[[Session, UUID, UUID], "tuple[int, int] | None"]
_SPEED: list[SpeedInstead] = []


def bind_speed_instead(port: SpeedInstead | None) -> None:
    _SPEED[:] = [] if port is None else [port]


def speed_instead(
    db: Session, tenant_id: UUID, service_id: UUID
) -> tuple[int, int] | None:
    return _SPEED[0](db, tenant_id, service_id) if _SPEED else None


#: ``(db, tenant_id, service_id, device_ref, actor_ref, fetch)``: a device was left at
#: the old place; whoever keeps devices takes it off the service.
LeftBehind = Callable[[Session, UUID, UUID, str, str, bool], None]
_LEFT: list[LeftBehind] = []


def bind_left_behind(port: LeftBehind | None) -> None:
    _LEFT[:] = [] if port is None else [port]


def left_behind(
    db: Session,
    tenant_id: UUID,
    service_id: UUID,
    device_ref: str,
    actor_ref: str,
    *,
    fetch: bool = True,
) -> None:
    """``fetch`` off: taken off, and no visit is drafted to get it."""
    told = _LEFT[0] if _LEFT else _partner(LEFT_BEHIND_POINT)
    if told is not None:
        told(db, tenant_id, service_id, device_ref, actor_ref, fetch)


#: ``(ctx, service_id, address_id, served_site)``: staff's "Move" becomes the
#: same request a customer's move is. Unbound, the service is moved at once.
MoveRoad = Callable[["Any", UUID, str, str], None]
_MOVE_ROAD: list[MoveRoad] = []


def bind_move_road(port: MoveRoad | None) -> None:
    _MOVE_ROAD[:] = [] if port is None else [port]


def move_road() -> MoveRoad | None:
    return _MOVE_ROAD[0] if _MOVE_ROAD else None
