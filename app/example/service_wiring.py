"""How services meet the subscriptions, the network and the use of the example
company. The service modules know none of these; this file binds them."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from dotmac_billing.models import BillingAccount
from dotmac_billing.money_back import AFTER_BOUNCE
from dotmac_commercial_agreements import contract_rules, contracts
from dotmac_customers.models import CustomerAccount, CustomerAddress
from dotmac_customers.points import COVERAGE_POINT
from dotmac_durable_timers import enqueue_task
from dotmac_inventory.models import Serial
from dotmac_ipam.models import (
    SubscriberAdditionalRoute,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    Contribution,
    ContributionError,
    Partner,
    active_contributions,
)
from dotmac_kernel.display import company_zone
from dotmac_kernel.identity import normalize_serial
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.places import Place
from dotmac_kernel.record_actions import after_action
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_money_flows import CHARGE_SOURCES_POINT
from dotmac_network_control import sending
from dotmac_people.planning import rate_for
from dotmac_pon_access.contracts import Owner
from dotmac_pon_access.models import Ont
from dotmac_pon_access.service import (
    bind_charged,
    left_with_customer,
    taken_off,
    whose,
)
from dotmac_projects import bind_rates
from dotmac_reseller_management.models import (
    ResellerAccount,
    ResellerCustomerAccountBinding,
)
from dotmac_service_access_policy import (
    AccessInputDecision,
    AccessSignal,
    OpenCause,
    RecordAccessInputV2,
    StoredAccessStamp,
    bind_causes,
    decide_access_input,
)
from dotmac_service_changes.contracts import ServiceChangeStatus
from dotmac_service_changes.fee import Payer as ChangePayer
from dotmac_service_changes.fee import bind_payer as bind_change_payer
from dotmac_service_changes.models import ServiceChangeRequest
from dotmac_service_changes.ports import bind_visit_failed, bind_visit_maker
from dotmac_service_changes.requests import request_move
from dotmac_services.models import ServiceInstance
from dotmac_services.payers_link import last_line
from dotmac_services.ports import (
    addresses,
    bind_charging_told,
    bind_contract_day,
    bind_device_theirs,
    bind_move_road,
    bind_people,
    bind_places,
    bind_report_order,
    bind_taken_off,
)
from dotmac_services.running import (
    device_return,
    follow_name,
    follow_subscription,
    out_device,
    replan,
    serve_device,
    standing_causes,
)
from dotmac_services.settings import (
    DEVICE_CHARGED,
    END_BRING_TEXT,
    END_VISIT_TEXT,
    start_on_install_codes,
)
from dotmac_subscriptions import charging_on, speeds_of
from dotmac_subscriptions.actions import (
    ChargeRunTimer,
    bind_contract_ports,
)
from dotmac_subscriptions.charges import (
    bind_installed_plans,
    company_midnight,
    installed_plans_bound,
)
from dotmac_subscriptions.contract_end import (
    bind_contract_end,
    contract_last_day,
    end_on_day,
    take_back_end,
)
from dotmac_subscriptions.end_notices import bind_end_device
from dotmac_subscriptions.jobs import CHARGE_ACCOUNT_TASK, ChargeAccountArgs
from dotmac_subscriptions.models import (
    Offer,
    OfferVersion,
    SubscriptionContract,
    SubscriptionContractVersion,
)
from dotmac_subscriptions.open_to import bind_resellers
from dotmac_subscriptions.sold_in import bind_customer_region
from dotmac_subscriptions.stop_warnings import bind_customer_people
from dotmac_subscriptions.vocabulary import SubscriptionVocabularyRegistry
from dotmac_usage_rating.month_use import bind_people as bind_usage_people
from dotmac_usage_rating.periods import payer_port
from dotmac_work_orders import (
    bind_old_device,
    bind_service_of_change,
    bind_visits_of,
    collection_done,
    is_collection,
)
from dotmac_work_orders.field import Place as VisitPlace
from dotmac_work_orders.field import bind_place as bind_visit_place
from dotmac_work_orders.models import VisitMaterial, WorkOrder
from dotmac_work_orders.records import bind_visit_address, bind_visit_plan, draft_move
from sqlalchemy import event, func, inspect, or_, select
from sqlalchemy.orm import Session, object_session

from app.example import time_billing, working_hours
from app.example.device_charge import CHARGING, DEVICE_SOURCE
from app.example.modules import MODULES


class _Causes:
    """What the access rules read: the one list of why a service is off."""

    def open_causes(
        self, db: Session, tenant_id: UUID, service_reference: str
    ) -> Sequence[OpenCause] | None:
        try:
            ref = UUID(service_reference)
        except ValueError:
            return None
        service = db.scalar(
            select(ServiceInstance).where(
                ServiceInstance.tenant_id == tenant_id,
                (ServiceInstance.id == ref)
                | (
                    (ServiceInstance.subscription_id == ref)
                    & ServiceInstance.terminated_at.is_(None)
                ),
            )
        )
        if service is None:
            return None
        return [
            OpenCause(cause.kind.value, cause.source.value)
            for cause in standing_causes(db, service)
        ]


def _end_device_words(db: Session, tenant_id: UUID, subscription_id: UUID) -> str:
    """What happens to our device when the subscription's service ends."""
    row = db.scalar(
        select(ServiceInstance).where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.subscription_id == subscription_id,
        )
    )
    spec = None
    if row is not None:
        chosen = device_return(db, row)
        spec = {"visit": END_VISIT_TEXT, "brings": END_BRING_TEXT}.get(chosen)
    if spec is None:
        return ""
    return str(resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id) or "")


def _account_people(db: Session, tenant_id: UUID, customer_id: UUID) -> list[UUID]:
    return list(
        db.scalars(
            select(CustomerAccount.party_id).where(
                CustomerAccount.tenant_id == tenant_id,
                CustomerAccount.id == customer_id,
            )
        )
    )


def _report_order(seen: int | None, currently: bool, version: int, active: bool) -> str:
    """The access policy's rule, asked with what a cause holds of a report."""
    if seen is None or (version == 0 and seen == 0):
        return "apply"
    at = datetime(2000, 1, 1, tzinfo=UTC)
    said = decide_access_input(
        StoredAccessStamp(seen, currently, "held", at, "held"),
        RecordAccessInputV2(
            "held", AccessSignal.PREPAID_DEPLETED, active, "held", at, version, "held"
        ),
    )
    return {
        AccessInputDecision.APPLY: "apply",
        AccessInputDecision.IDEMPOTENT: "same",
        AccessInputDecision.REFUSE_STALE: "stale",
    }.get(said, "conflict")


def _follow(
    ctx: ListContext, model: type, code: str, record_id: UUID, key: object
) -> None:
    """A subscription's action is followed in the same save; the run repairs
    what was missed."""
    if model is not SubscriptionContract:
        return
    follow_subscription(
        ctx.db,
        tenant_id=ctx.tenant_id,
        subscription_id=record_id,
        actor_ref=ctx.actor_id,
        now=datetime.now(UTC),
    )


def _charging_on(db: Session, tenant_id: UUID) -> bool:
    return charging_on(db, tenant_id, datetime.now(UTC))


module = ModuleManifest(
    code="example_services",
    version="0.1.0a1",
    job_package="app",  # follow_speeds is wired here
    core=False,
    dependencies=(
        "services",
        "network_access",
        "service_changes",
        "pon_access",
        "money_flows",
    ),
    works_with=("network_control",),
    contributions=(
        Contribution(sending.CHARGING_ON, Partner("example_services", _charging_on)),
        Contribution("pon_access.device_charge", Partner("example_services", CHARGING)),
        Contribution(CHARGE_SOURCES_POINT, DEVICE_SOURCE),
    ),
)


def _contracts() -> None:
    """What ending, taking over and the announcements of a subscription need."""
    bind_contract_ports(
        ChargeRunTimer(), SubscriptionVocabularyRegistry.from_manifests(MODULES)
    )
    bind_customer_people(_account_people)
    bind_contract_end(contract_rules.service_last_day)
    contracts.END_SERVICES[:] = [end_on_day]
    contracts.END_TAKEN_BACK[:] = [take_back_end]
    bind_contract_day(contract_last_day)
    bind_end_device(_end_device_words)
    bind_customer_region(_service_region)
    bind_resellers(_reseller_of, _resellers)


def _queue_account_charge(db: Session, tenant_id: UUID, account_id: UUID) -> None:
    """After a bounce, in the bounce's own save: it holds the account, so this
    only queues and locks no service."""
    enqueue_task(
        db,
        tenant_id=tenant_id,
        task=CHARGE_ACCOUNT_TASK,
        args=ChargeAccountArgs(billing_account_id=account_id),
        dedupe_key=f"{CHARGE_ACCOUNT_TASK}:{account_id}:{uuid4().hex}",
    )


def _address_said(address: CustomerAddress) -> str:
    """Street, number and town."""
    street = " ".join(filter(None, (address.house_number, address.street)))
    db = object_session(address)
    place = None if db is None else db.get(Place, address.area_id)
    town = None if place is None else place.name
    return ", ".join(filter(None, (street, town)))[:160]


def _words_at(db: Session, address_id: UUID | None) -> str:
    row = None if address_id is None else db.get(CustomerAddress, address_id)
    return "" if row is None else _address_said(row)


def _coverage_said(db: Session, tenant_id: UUID, address: CustomerAddress) -> str:
    try:
        answerers = active_contributions(COVERAGE_POINT)
    except ContributionError:
        answerers = []
    if not answerers or address.latitude is None:
        return "coverage not known"
    said = answerers[0].target.answer(  # type: ignore[attr-defined]
        db, TenantScope(tenant_id), address.latitude, address.longitude
    )
    return f"coverage: {getattr(said, 'value', said)}"


def _addresses(db: Session, tenant_id: UUID, *where: Any) -> list[CustomerAddress]:
    return list(
        db.scalars(
            select(CustomerAddress)
            .where(
                CustomerAddress.tenant_id == tenant_id,
                CustomerAddress.in_use.is_(True),
                *where,
            )
            .order_by(CustomerAddress.street)
            .limit(50)
        )
    )


def _service_region(
    db: Session, tenant_id: UUID, subscription_id: UUID | None, _customer: UUID | None
) -> UUID | None:
    """The region of the place of the address the subscription's service is at;
    None: no service yet, no address, or no region chosen for the place."""
    if subscription_id is None:
        return None
    return db.scalar(
        select(Place.region_id)
        .join(CustomerAddress, CustomerAddress.area_id == Place.id)
        .join(ServiceInstance, ServiceInstance.address_id == CustomerAddress.id)
        .where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.subscription_id == subscription_id,
            CustomerAddress.tenant_id == tenant_id,
            Place.tenant_id == tenant_id,
        )
        .limit(1)
    )


def _reseller_of(db: Session, tenant_id: UUID, customer_id: UUID) -> UUID | None:
    return db.scalar(
        select(ResellerCustomerAccountBinding.account_id).where(
            ResellerCustomerAccountBinding.tenant_id == tenant_id,
            ResellerCustomerAccountBinding.customer_id == customer_id,
            ResellerCustomerAccountBinding.ended_at.is_(None),
        )
    )


def _resellers(db: Session, tenant_id: UUID) -> list[tuple[UUID, str]]:
    rows = db.execute(
        select(ResellerAccount.id, ResellerAccount.name)
        .where(
            ResellerAccount.tenant_id == tenant_id, ResellerAccount.status == "active"
        )
        .order_by(ResellerAccount.name)
    )
    return [(key, name) for key, name in rows]


class _ServicePlaces:
    def of_service(
        self, db: Session, tenant_id: UUID, service_id: UUID
    ) -> list[tuple[str, str]]:
        service = db.get(ServiceInstance, service_id)
        if service is None or service.tenant_id != tenant_id:
            return []
        return [
            (
                str(row.id),
                f"{_address_said(row)} ({_coverage_said(db, tenant_id, row)})",
            )
            for row in _addresses(
                db, tenant_id, CustomerAddress.account_id == service.customer_id
            )
        ]

    def words(
        self, db: Session, tenant_id: UUID, service_id: UUID, address_id: str
    ) -> str | None:
        allowed = {ref for ref, _ in self.of_service(db, tenant_id, service_id)}
        if address_id not in allowed:
            return None
        row = db.get(CustomerAddress, UUID(address_id))
        return None if row is None else _address_said(row)

    def of_customer(
        self, db: Session, tenant_id: UUID, customer_id: UUID, address_id: str
    ) -> str | None:
        rows = _addresses(db, tenant_id, CustomerAddress.account_id == customer_id)
        return next(
            (_address_said(row) for row in rows if str(row.id) == address_id), None
        )

    def of_accounts(
        self, db: Session, tenant_id: UUID, accounts: Any
    ) -> list[tuple[str, str]]:
        return [
            (
                str(row.id),
                f"{_address_said(row)} ({_coverage_said(db, tenant_id, row)})",
            )
            for row in _addresses(
                db, tenant_id, CustomerAddress.account_id.in_(accounts)
            )
        ]

    def search(self, db: Session, tenant_id: UUID, words: str) -> list[tuple[str, str]]:
        where = [CustomerAddress.street.icontains(words, autoescape=True)]
        rows = _addresses(db, tenant_id, *(where if words else []))
        return [(str(row.id), self._labelled(db, tenant_id, row)) for row in rows]

    def label(self, db: Session, tenant_id: UUID, address_id: str) -> str | None:
        try:
            row = db.get(CustomerAddress, UUID(address_id))
        except ValueError:
            return None
        if row is None or row.tenant_id != tenant_id or not row.in_use:
            return None
        return self._labelled(db, tenant_id, row)

    def _labelled(self, db: Session, tenant_id: UUID, row: CustomerAddress) -> str:
        account = db.get(CustomerAccount, row.account_id)
        name = "" if account is None else f"{account.account_number}: "
        return f"{name}{_address_said(row)} ({_coverage_said(db, tenant_id, row)})"


def _change_payer(db: Session, tenant_id: UUID, service_id: UUID) -> ChangePayer | None:
    port = payer_port()
    held = None if port is None else port.payer(db, tenant_id, service_id)
    if held is None:
        return None
    account = db.get(BillingAccount, held.billing_account_id)
    if account is None:
        return None
    return ChangePayer(
        billing_account_id=held.billing_account_id, currency=str(account.currency)
    )


def _visit_failed(db: Session, tenant_id: UUID, request_id: UUID) -> bool:
    """Cancelled, with no other visit of this move left."""
    states = db.scalars(
        select(WorkOrder.status).where(
            WorkOrder.tenant_id == tenant_id,
            WorkOrder.change_request_id == request_id,
        )
    ).all()
    return bool(states) and all(str(one) == "canceled" for one in states)


def _visit_addresses(
    db: Session, tenant_id: UUID, request_ids: Sequence[UUID]
) -> dict[UUID, str]:
    keeper = addresses()
    if keeper is None:
        return {}
    found = {one: keeper.held_by(db, tenant_id, one) for one in request_ids}
    return {one: address for one, address in found.items() if address}


def _move_visit(db: Session, row: ServiceChangeRequest, now: datetime) -> str:
    """The visit of an agreed move, filled in; nothing where one is open."""
    open_one = db.scalar(
        select(WorkOrder.id).where(
            WorkOrder.tenant_id == row.tenant_id,
            WorkOrder.change_request_id == row.id,
            WorkOrder.status != "canceled",
        )
    )
    if open_one is not None or row.service_id is None:
        return "no visit to make"
    customer = row.customer_id
    parties = [] if customer is None else _account_people(db, row.tenant_id, customer)
    draft_move(
        db,
        tenant_id=row.tenant_id,
        request_id=row.id,
        service_id=row.service_id,
        title=f"Move {row.label or 'a service'}",
        address=_words_at(db, row.target_address_id),
        customer=parties[0] if parties else None,
    )
    return ""


def _move_road(ctx: ListContext, service_id: UUID, address: str, site: str) -> None:
    service = ctx.db.get(ServiceInstance, service_id)
    if (
        service is None
        or service.customer_id is None
        or not ctx.can("service_changes.change_request.write")
    ):
        raise ActionRefused("A move can't be asked for this service")
    request_move(ctx, service_id, service.customer_id, address, site)


def _plan_on_day(
    db: Session, tenant_id: UUID, visits: Sequence[tuple[UUID, UUID, date | None]]
) -> dict[UUID, str]:
    """The plan and speed each visit's service will have on the day."""
    out: dict[UUID, str] = {}
    for visit_id, service_id, day in visits:
        service = db.get(ServiceInstance, service_id)
        if service is None or service.subscription_id is None:
            continue
        code = db.scalar(
            select(ServiceChangeRequest.requested_offer_reference).where(
                ServiceChangeRequest.tenant_id == tenant_id,
                ServiceChangeRequest.service_id == service_id,
                ServiceChangeRequest.requested_offer_reference.is_not(None),
                ServiceChangeRequest.status == ServiceChangeStatus.APPROVED,
                or_(
                    ServiceChangeRequest.effective_from.is_(None),
                    day is None
                    or func.date(
                        func.timezone(
                            str(company_zone(db, tenant_id)),
                            ServiceChangeRequest.effective_from,
                        )
                    )
                    <= day,
                ),
            )
        )
        if code is not None:
            found = db.execute(
                select(Offer.code, OfferVersion.down_kbps, OfferVersion.up_kbps)
                .join(OfferVersion, OfferVersion.offer_id == Offer.id)
                .where(Offer.tenant_id == tenant_id, Offer.code == code)
                .order_by(OfferVersion.version.desc())
            ).first()
            speed = None if found is None or found[1] is None else found[1:]
        else:
            line = last_line(db, tenant_id, service.subscription_id)
            version = (
                None if line is None else db.get(OfferVersion, line.offer_version_id)
            )
            plan = None if version is None else db.get(Offer, version.offer_id)
            code = None if plan is None else plan.code
            # the speed at the end of the visit's day
            at = None
            if day is not None:
                after = company_midnight(db, tenant_id, day + timedelta(days=1))
                at = after - timedelta(seconds=1)
            said_then = speeds_of(db, tenant_id, service.subscription_id, at)
            speed = None
            if said_then and said_then.down_kbps and said_then.up_kbps:
                speed = said_then.down_kbps, said_then.up_kbps
        if code is None:
            continue
        said = "" if speed is None else f", {speed[0]} down / {speed[1]} up kbit/s"
        out[visit_id] = f"{code}{said}"
    return out


def _visits_of(
    db: Session, tenant_id: UUID, account_id: UUID
) -> tuple[list[UUID], list[UUID]]:
    services = db.scalars(
        select(ServiceInstance.id).where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.customer_id == account_id,
        )
    )
    return _account_people(db, tenant_id, account_id), list(services)


_AFTER_SAVE = "service_followups"


def _noticed(session: Session, _context: object) -> None:
    """Devices that changed hands and subscription terms that took effect."""
    found: set[tuple[str, UUID, str, str]] = session.info.setdefault(_AFTER_SAVE, set())
    for row in (*session.new, *session.dirty):
        if isinstance(row, Ont):
            history = inspect(row).attrs.service_subject_ref.history
            if not history.has_changes():
                continue
            for ref in history.added or ():
                if ref:
                    found.add(("given", row.tenant_id, str(ref), row.serial_number))
            for ref in history.deleted or ():
                if ref:
                    found.add(("device", row.tenant_id, str(ref), row.serial_number))
        elif (
            isinstance(row, SubscriptionContractVersion)
            and str(row.state) == "effective"
            and inspect(row).attrs.state.history.has_changes()
        ):
            found.add(("terms", row.tenant_id, str(row.contract_id), ""))
        elif isinstance(row, SubscriberAdditionalRoute):
            of = str(row.subscription_id or "")
            found.add(("routes", row.tenant_id, of, str(row.subscriber_id)))


def _follow_up(session: Session) -> None:
    """Before the save closes: the services concerned follow and the network
    is told at once."""
    session.flush()
    found = session.info.pop(_AFTER_SAVE, set())
    given = {ref: serial for what, _, ref, serial in found if what == "given"}
    # a service given a device needs no second look for the one taken from it
    for what, tenant_id, ref, serial in sorted(found, key=str):
        if what == "device" and ref in given:
            continue
        now = datetime.now(UTC)
        if what == "routes":
            # the block's own service, or every service of its customer
            which = (
                ServiceInstance.id == UUID(ref)
                if ref
                else ServiceInstance.customer_id == UUID(serial)
            )
            for service_id in session.scalars(
                select(ServiceInstance.id).where(
                    ServiceInstance.tenant_id == tenant_id, which
                )
            ).all():
                replan(session, tenant_id, service_id, actor_ref="ipam", now=now)
            continue
        if what == "terms":
            follow_name(session, tenant_id, UUID(ref))
            for service_id in session.scalars(
                select(ServiceInstance.id).where(
                    ServiceInstance.tenant_id == tenant_id,
                    ServiceInstance.subscription_id == UUID(ref),
                )
            ).all():
                replan(session, tenant_id, service_id, actor_ref="plan", now=now)
            continue
        try:
            service_id = UUID(ref)
        except ValueError:
            continue
        held = given.get(ref) or session.scalar(
            select(Ont.serial_number)
            .where(Ont.tenant_id == tenant_id, Ont.service_subject_ref == ref)
            .order_by(Ont.serial_number)
        )
        serve_device(
            session,
            tenant_id,
            service_id,
            device_ref=held,
            taken=serial,
            actor_ref="device-change",
            now=now,
        )


def _dropped(session: Session) -> None:
    session.info.pop(_AFTER_SAVE, None)


def _service_of_change(
    db: Session, tenant_id: UUID, request_id: UUID
) -> tuple[UUID | None, bool]:
    row = db.get(ServiceChangeRequest, request_id)
    if row is None or row.tenant_id != tenant_id:
        return None, False
    return row.service_id, row.requested_offer_reference is None


def _place_of_visit(db: Session, visit: WorkOrder) -> VisitPlace:
    """The service's address, else the customer's only address in use."""
    service = None
    try:
        ref = visit.service_id or UUID(visit.service_ref or "")
    except ValueError:
        ref = None
    if ref is not None:
        service = db.scalar(
            select(ServiceInstance).where(
                ServiceInstance.tenant_id == visit.tenant_id,
                or_(ServiceInstance.id == ref, ServiceInstance.subscription_id == ref),
            )
        )
    owner = None if service is None else service.customer_id
    if service is None and ref is not None:  # sold, the service not made yet
        contract = db.get(SubscriptionContract, ref)
        if contract is not None and contract.tenant_id == visit.tenant_id:
            owner = contract.customer_id
    accounts = [] if owner is None else [owner]
    if owner is None and visit.customer_id is not None:
        accounts = list(
            db.scalars(
                select(CustomerAccount.id).where(
                    CustomerAccount.tenant_id == visit.tenant_id,
                    CustomerAccount.party_id == visit.customer_id,
                )
            )
        )
    address = None
    moving = None
    if visit.change_request_id is not None:
        moving = db.get(ServiceChangeRequest, visit.change_request_id)
    if moving is not None:  # the new place only: never the old one's notes
        if moving.target_address_id is not None:
            address = db.get(CustomerAddress, moving.target_address_id)
    elif service is not None and service.address_id is not None:
        address = db.get(CustomerAddress, service.address_id)
    elif accounts:
        found = _addresses(
            db, visit.tenant_id, CustomerAddress.account_id.in_(accounts)
        )
        address = found[0] if len(found) == 1 else None  # never a guess
    people = [] if owner is None else _account_people(db, visit.tenant_id, owner)
    notes = []
    if address is not None and address.directions:
        notes.append(address.directions)
    if address is not None and address.latitude is not None:
        notes.append(f"Map point: {address.latitude}, {address.longitude}")
    return VisitPlace(
        address="" if address is None else _address_said(address),
        notes=". ".join(notes),
        customer=people[0] if people else None,
        point=(
            None
            if address is None or address.latitude is None
            else (float(address.latitude), float(address.longitude))
        ),
    )


def _theirs(db: Session, service: ServiceInstance, serial: str) -> bool:
    return whose(db, service.tenant_id, serial) is not Owner.LENT


def _asks_old_device(db: Session, visit: WorkOrder) -> bool:
    """A visit that fetches the service's device, or takes another of the same
    kind of item along: what became of the old one is asked."""
    if visit.service_id is None:
        return False
    service = db.get(ServiceInstance, visit.service_id)
    held = "" if service is None else normalize_serial(out_device(service))
    if service is None or not held or _theirs(db, service, held):
        return False
    if is_collection(db, visit, out_device(service)):
        return True
    items = set(
        db.scalars(
            select(Serial.item_id).where(
                Serial.tenant_id == visit.tenant_id,
                func.upper(func.trim(Serial.serial_number)) == held,
            )
        )
    )
    return any(
        line.item_id in items
        and any(
            normalize_serial(one) != held
            for one in re.split(r"[,\n]", line.serial_numbers or "")
            if one.strip()
        )
        for line in db.scalars(
            select(VisitMaterial).where(
                VisitMaterial.tenant_id == visit.tenant_id,
                VisitMaterial.work_order_id == visit.id,
            )
        )
    )


def _taken_off(
    db: Session, tenant_id: UUID, since_before: datetime, since_after: datetime
) -> list[tuple[str, str, bool]]:
    found = []
    for ref, serial in taken_off(db, tenant_id, since_before, since_after):
        try:
            service_id = UUID(ref)
        except ValueError:
            continue
        if collection_done(
            db, tenant_id=tenant_id, service_id=service_id, device_ref=serial
        ):
            continue
        found.append((ref, serial, left_with_customer(db, tenant_id, serial)))
    return found


def _charged(db: Session, tenant_id: UUID) -> bool:
    return bool(
        resolve_value(
            db, DEVICE_CHARGED.domain, DEVICE_CHARGED.key, tenant_id=tenant_id
        )
    )


def install() -> None:
    bind_installed_plans(start_on_install_codes)
    if _queue_account_charge not in AFTER_BOUNCE:
        AFTER_BOUNCE.append(_queue_account_charge)
    bind_charging_told(installed_plans_bound)
    bind_service_of_change(_service_of_change)
    bind_rates(rate_for)
    time_billing.install()
    working_hours.install()
    bind_causes(_Causes())
    bind_people(_account_people)
    _contracts()
    bind_report_order(_report_order)
    bind_usage_people(_account_people)
    after_action(_follow)
    bind_places(_ServicePlaces())
    bind_visit_failed(_visit_failed)
    bind_visit_address(_visit_addresses)
    bind_visit_plan(_plan_on_day)
    bind_visit_maker(_move_visit)
    bind_device_theirs(_theirs)
    bind_taken_off(_taken_off)
    bind_charged(_charged)
    bind_old_device(_asks_old_device)
    bind_visits_of(_visits_of)
    bind_visit_place(_place_of_visit)
    bind_move_road(_move_road)
    bind_change_payer(_change_payer)
    for name, listener in (
        ("after_flush", _noticed),
        ("before_commit", _follow_up),
        ("after_rollback", _dropped),
    ):
        if not event.contains(Session, name, listener):
            event.listen(Session, name, listener)


__all__ = ["install", "module"]
