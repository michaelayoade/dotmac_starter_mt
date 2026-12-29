"""Flush-only provider-neutral OLT/ONT/PON lifecycle owner."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import (
    ContributionError,
    active_contributions,
    followers,
    held_by,
)
from dotmac_kernel.display import company_day
from dotmac_kernel.identity import normalize_serial
from dotmac_kernel.lists import ListContext
from dotmac_kernel.messaging import enqueue_event
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_pon_access.contracts import (
    AdmitOnt,
    AssignOnt,
    BackupEvidence,
    CommissioningResult,
    CommissionOnt,
    DesiredConfigState,
    DesiredServiceQuery,
    DesiredServiceSnapshot,
    OltLookup,
    OltSnapshot,
    OltState,
    OntLookup,
    OntSnapshot,
    OntState,
    Owner,
    PonDriftReport,
    PonPortLookup,
    PonPortSnapshot,
    ReconcilePon,
    RecordBackupEvidence,
    RecordPonObservation,
    RegisterOlt,
    RegisterPonPort,
    SetDesiredService,
)
from dotmac_pon_access.fibre_end import no_such_end
from dotmac_pon_access.models import (
    BackupEvidenceRow,
    DesiredService,
    Olt,
    Ont,
    PonEvent,
    PonObservation,
    PonPort,
    PonReconciliation,
)


class PonAccessError(ValueError):
    """Base PON contract violation."""


class PonAccessNotFound(PonAccessError):
    """A tenant-owned PON aggregate was not found."""


class PonAccessConflict(PonAccessError):
    """The expected state or idempotency contract changed."""


class NotWithCustomer(PonAccessConflict):
    pass


class StillWithCustomer(PonAccessConflict):
    pass


class StillOwed(PonAccessConflict):
    """It has to come back: receive it, or say it is not coming back."""


class NotCleared(PonAccessConflict):
    pass


class NothingOwed(ValueError):
    """This device is not on the list of what has to come back."""


class NothingToLookAt(PonAccessConflict):
    pass


def _clean(value: str, label: str) -> str:
    result = value.strip()
    if not result:
        raise PonAccessError(f"{label} must not be blank")
    return result


#: A customer's device changed, or left a service. Each names the service and
#: the devices, so that whoever keeps the service can follow.
SWAPPED_EVENT = "pon_access.customer_device.swapped.v1"
TAKEN_OFF_EVENT = "pon_access.customer_device.taken_off.v1"
#: A device with nobody was given to a service.
GIVEN_EVENT = "pon_access.customer_device.given.v1"


def _tell_taken_off(db: Session, row: Ont, service_ref: str) -> None:
    enqueue_event(
        db,
        tenant_id=row.tenant_id,
        event_type=TAKEN_OFF_EVENT,
        payload={
            "service_ref": service_ref,
            "device_id": str(row.id),
            "serial_number": row.serial_number,
        },
    )


def _event(
    db: Session,
    *,
    tenant_id: UUID,
    aggregate_ref: str,
    event_type: str,
    evidence_ref: str,
    payload: dict[str, str],
    occurred_at: datetime,
) -> None:
    db.add(
        PonEvent(
            tenant_id=tenant_id,
            aggregate_ref=aggregate_ref,
            event_type=event_type,
            evidence_ref=evidence_ref,
            payload=payload,
            occurred_at=occurred_at,
        )
    )


def _olt_snapshot(row: Olt) -> OltSnapshot:
    return OltSnapshot(
        id=row.id,
        tenant_id=row.tenant_id,
        code=row.code,
        name=row.name,
        management_ref=row.management_ref,
        vendor_family=row.vendor_family,
        capability_codes=tuple(row.capability_codes),
        state=OltState(row.state),
        node_ref=row.node_ref,
        asset_ref=row.asset_ref,
        created_at=row.created_at,
    )


def _port_snapshot(row: PonPort) -> PonPortSnapshot:
    return PonPortSnapshot(
        id=row.id,
        tenant_id=row.tenant_id,
        olt_id=row.olt_id,
        slot=row.slot,
        port=row.port,
        label=row.label,
        capacity=row.capacity,
        fiber_endpoint_ref=row.fiber_endpoint_ref,
        created_at=row.created_at,
    )


def _ont_snapshot(row: Ont) -> OntSnapshot:
    return OntSnapshot(
        id=row.id,
        tenant_id=row.tenant_id,
        serial_number=row.serial_number,
        vendor_family=row.vendor_family,
        pon_port_id=row.pon_port_id,
        state=OntState(row.state),
        service_subject_ref=row.service_subject_ref,
        assignment_ref=row.assignment_ref,
        registration_ref=row.registration_ref,
        asset_ref=row.asset_ref,
        admitted_at=row.admitted_at,
        commissioned_at=row.commissioned_at,
    )


def _desired_snapshot(row: DesiredService) -> DesiredServiceSnapshot:
    return DesiredServiceSnapshot(
        id=row.id,
        tenant_id=row.tenant_id,
        ont_id=row.ont_id,
        service_ref=row.service_ref,
        profile_code=row.profile_code,
        vlan_ref=row.vlan_ref,
        ip_assignment_ref=row.ip_assignment_ref,
        desired_fingerprint=row.desired_fingerprint,
        observed_fingerprint=row.observed_fingerprint,
        state=DesiredConfigState(row.state),
        decision_ref=row.decision_ref,
        updated_at=row.updated_at,
    )


def _backup_snapshot(row: BackupEvidenceRow) -> BackupEvidence:
    return BackupEvidence(
        id=row.id,
        tenant_id=row.tenant_id,
        olt_id=row.olt_id,
        backup_ref=row.backup_ref,
        configuration_fingerprint=row.configuration_fingerprint,
        captured_at=row.captured_at,
        source_ref=row.source_ref,
    )


def register_olt(db: Session, *, tenant_id: UUID, command: RegisterOlt) -> OltSnapshot:
    capabilities = tuple(
        dict.fromkeys(
            _clean(code, "capability code") for code in command.capability_codes
        )
    )
    if not capabilities:
        raise PonAccessError(
            "OLT must declare at least one provider-neutral capability"
        )
    now = datetime.now(UTC)
    row = Olt(
        tenant_id=tenant_id,
        code=_clean(command.code, "OLT code"),
        name=_clean(command.name, "OLT name"),
        management_ref=_clean(command.management_ref, "management reference"),
        vendor_family=_clean(command.vendor_family, "vendor family"),
        capability_codes=list(capabilities),
        state=OltState.ACTIVE.value,
        node_ref=command.node_ref,
        asset_ref=command.asset_ref,
        created_at=now,
    )
    try:
        from dotmac_kernel.db import conflict_savepoint

        with conflict_savepoint(db):
            db.add(row)
            db.flush()
            _event(
                db,
                tenant_id=tenant_id,
                aggregate_ref=f"olt:{row.id}",
                event_type="olt_registered",
                evidence_ref=row.management_ref,
                payload={"code": row.code, "vendor_family": row.vendor_family},
                occurred_at=now,
            )
            db.flush()
    except IntegrityError as exc:
        raise PonAccessConflict("OLT code already exists") from exc
    return _olt_snapshot(row)


def register_pon_port(
    db: Session, *, tenant_id: UUID, command: RegisterPonPort
) -> PonPortSnapshot:
    if command.slot < 0 or command.port < 0 or command.capacity <= 0:
        raise PonAccessError(
            "PON port position must be non-negative and capacity positive"
        )
    olt = db.scalar(
        select(Olt)
        .where(Olt.tenant_id == tenant_id, Olt.id == command.olt_id)
        .with_for_update()
    )
    if olt is None:
        raise PonAccessNotFound("OLT not found")
    if OltState(olt.state) is OltState.RETIRED:
        raise PonAccessConflict("cannot add a port to a retired OLT")
    if no_such_end(db, tenant_id, command.fiber_endpoint_ref):
        raise PonAccessNotFound(
            "There is no cable end with that name. Record it in the fibre "
            "records first, or leave it empty."
        )
    row = PonPort(
        tenant_id=tenant_id,
        olt_id=olt.id,
        slot=command.slot,
        port=command.port,
        label=_clean(command.label, "PON port label"),
        capacity=command.capacity,
        fiber_endpoint_ref=command.fiber_endpoint_ref,
        created_at=datetime.now(UTC),
    )
    try:
        from dotmac_kernel.db import conflict_savepoint

        with conflict_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        raise PonAccessConflict("PON port position already exists") from exc
    return _port_snapshot(row)


def admit_ont(db: Session, *, tenant_id: UUID, command: AdmitOnt) -> OntSnapshot:
    port = db.scalar(
        select(PonPort)
        .where(PonPort.tenant_id == tenant_id, PonPort.id == command.pon_port_id)
        .with_for_update()
    )
    if port is None:
        raise PonAccessNotFound("PON port not found")
    if port.retired_on is not None:
        raise PonAccessConflict("a retired PON port takes no device")
    olt = db.scalar(
        select(Olt).where(Olt.tenant_id == tenant_id, Olt.id == port.olt_id)
    )
    if olt is None or OltState(olt.state) is not OltState.ACTIVE:
        raise PonAccessConflict("ONT admission requires an active OLT")
    active_count = db.scalar(
        select(func.count())
        .select_from(Ont)
        .where(
            Ont.tenant_id == tenant_id,
            Ont.pon_port_id == port.id,
            Ont.state != OntState.RETIRED.value,
        )
    )
    if int(active_count or 0) >= port.capacity:
        raise PonAccessConflict("PON port capacity is exhausted")
    serial = _clean(command.serial_number, "ONT serial number").upper()
    held = _retired(db, tenant_id, serial)
    row = held or Ont(tenant_id=tenant_id, serial_number=serial)
    row.device_kind = "ont"
    row.vendor_family = _clean(command.vendor_family, "vendor family")
    row.pon_port_id = port.id
    row.state = OntState.ADMITTED.value
    row.registration_ref = _clean(command.registration_ref, "registration reference")
    row.asset_ref = command.asset_ref
    row.admitted_at = command.observed_at
    row.retired_on = None
    try:
        from dotmac_kernel.db import conflict_savepoint

        with conflict_savepoint(db):
            db.add(row)
            db.flush()
            _event(
                db,
                tenant_id=tenant_id,
                aggregate_ref=f"ont:{row.id}",
                event_type="ont_admitted" if held is None else "ont_back_again",
                evidence_ref=row.registration_ref,
                payload={"pon_port_id": str(row.pon_port_id)},
                occurred_at=command.observed_at,
            )
            db.flush()
    except IntegrityError as exc:
        raise PonAccessConflict(
            "ONT serial or registration reference already exists"
        ) from exc
    return _ont_snapshot(row)


def _retired(db: Session, tenant_id: UUID, serial: str) -> Ont | None:
    """A retired record of this serial, taken up again as the same device. One
    written off as not coming back is not: it is received back first, so that
    stock and any charge hear of it."""
    return db.scalar(
        select(Ont)
        .where(
            Ont.tenant_id == tenant_id,
            Ont.serial_number == serial,
            Ont.retired_on.is_not(None),
            Ont.due_back_from.is_(None),
        )
        .with_for_update()
    )


def retire_ont(
    db: Session,
    *,
    tenant_id: UUID,
    ont_id: UUID,
    reason: str,
    actor_ref: str,
    now: datetime,
) -> None:
    """Replaced, lost or back in the store: the record ends and stays. Not one
    a customer has, nor one still to come back."""
    row = _held(db, tenant_id, ont_id)
    if row.retired_on is not None:
        raise PonAccessConflict("this device is retired already")
    if OntState(row.state) is OntState.RETIRED:
        # scrapped or lost: retiring would let its serial be admitted again
        raise PonAccessConflict("this device is scrapped already")
    if OntState(row.state) in _WITH_A_CUSTOMER:
        raise StillWithCustomer("take it off its customer's service first")
    if row.due_back_since is not None:
        raise StillOwed("this device still has to come back")
    why = _clean(reason, "reason")[:240]
    row.state = OntState.RETIRED.value
    row.retired_on = company_day(db, tenant_id, now)
    _event(
        db,
        tenant_id=tenant_id,
        aggregate_ref=f"ont:{row.id}",
        event_type="ont_retired",
        evidence_ref=why,
        payload={"by": actor_ref},
        occurred_at=now,
    )
    db.flush()


class HandOver(Protocol):
    """What is true about a customer's device, kept by whatever controls it and
    offered at ``pon_access.hand_over``: these go on while that module is off,
    so that a device never looks cleared because nobody kept count."""

    def release(
        self,
        db: Session,
        tenant_id: UUID,
        device_ref: str,
        holder: str,
        now: datetime,
    ) -> None: ...

    def receive(
        self, db: Session, tenant_id: UUID, device_ref: str, now: datetime
    ) -> None: ...

    def correct(
        self, db: Session, tenant_id: UUID, device_ref: str, holder: str
    ) -> None: ...

    def hand_to(
        self,
        db: Session,
        tenant_id: UUID,
        device_ref: str,
        holder: str,
        now: datetime,
    ) -> bool: ...

    def custody(
        self, db: Session, tenant_id: UUID, device_refs: Sequence[str]
    ) -> dict[str, str]: ...

    def holder(self, ctx: ListContext, device_ref: str) -> tuple[str, str]: ...


class DeviceActions(Protocol):
    """What a person has done to the device, offered at
    ``pon_access.device_actions``: stops while that module is off."""

    def carry(
        self,
        db: Session,
        tenant_id: UUID,
        old_ref: str,
        new_ref: str,
        now: datetime,
    ) -> None:
        """What the customer chose goes from their old device to the new."""
        ...

    def cleared(self, ctx: ListContext, device_ref: str, reason: str) -> bool: ...

    def restart(
        self,
        ctx: ListContext,
        device_ref: str,
        what: str,
        values: Mapping[str, Any],
    ) -> None: ...

    def look(self, ctx: ListContext, device_ref: str) -> None: ...


class _NothingKept:
    def holder(self, *args: object) -> tuple[str, str]:
        return "none", "No customer recorded"

    def release(self, *args: object) -> None:
        return None

    receive = correct = release

    def hand_to(self, *args: object) -> bool:
        return True

    def custody(self, *args: object) -> dict[str, str]:
        return {}


class _NothingReaches:
    def restart(self, *args: object) -> None:
        raise PonAccessError("nothing here reaches this device")

    look = restart

    def carry(self, *args: object) -> None:
        return None

    def cleared(self, *args: object) -> bool:
        return False


_LOG = logging.getLogger(__name__)

HAND_OVER_POINT: Final = "pon_access.hand_over"
DEVICE_ACTIONS_POINT: Final = "pon_access.device_actions"
#: Told ``(db, tenant_id, serial_number)`` when a device is received back.
DEVICE_RECEIVED: Final = "pon_access.device_received"
#: Who takes a device that came back onto its shelves, if anybody does. Its
#: entry's target has ``take_back(ctx, serial_number, {"found", "into"})``.
DEVICE_STOCK: Final = "pon_access.device_stock"
#: Checks asked ``(db, tenant_id=, serial_number=)`` before a device is given.
HAND_OUT_CHECK: Final = "pon_access.may_hand_out"


def _entry(point: str) -> Any:
    try:
        entries = active_contributions(point)
    except ContributionError:
        # not known is not the same as nothing kept
        raise PonAccessConflict("it is not set up how a device is cleared") from None
    return entries[0] if entries else None


def _hand_over_entry() -> Any:
    return _entry(HAND_OVER_POINT)


def _hand_over() -> HandOver:
    entry = _hand_over_entry()
    return _NothingKept() if entry is None else entry.target


def _device_actions() -> DeviceActions:
    entry = _entry(DEVICE_ACTIONS_POINT)
    return _NothingReaches() if entry is None else entry.target


def may_send(db: Session, *, tenant_id: UUID, device_ref: str, section: str) -> str:
    """This module's answer to whether something may be sent to a device: not
    to a customer device that is with no customer. Others are not its say."""
    state = db.scalar(
        select(Ont.state).where(
            Ont.tenant_id == tenant_id,
            func.upper(Ont.serial_number) == device_ref.strip().upper(),
        )
    )
    if state is None or OntState(state) in _WITH_A_CUSTOMER:
        return ""
    return "this device isn't with a customer"


_WITH_A_CUSTOMER: Final = (
    OntState.ASSIGNED,
    OntState.COMMISSIONED,
    OntState.SUSPENDED,
)


def _stock_partner() -> Any:
    try:
        entries = active_contributions(DEVICE_STOCK)
    except ContributionError:
        return None
    return entries[0].target if entries else None  # type: ignore[attr-defined]


#: ``(db, tenant_id) -> bool``: whether the customer pays for a device of ours
#: that does not come back. Unbound: no.
_CHARGED: list[Callable[[Session, UUID], bool]] = []


def bind_charged(port: Callable[[Session, UUID], bool] | None) -> None:
    _CHARGED[:] = [] if port is None else [port]


def whose(db: Session, tenant_id: UUID, serial_number: str) -> Owner:
    """What was said on the device; else sold, where stock sold it; else ours."""
    said = db.scalar(
        select(Ont.owner).where(
            Ont.tenant_id == tenant_id,
            func.upper(func.trim(Ont.serial_number)) == normalize_serial(serial_number),
        )
    )
    if said:
        return Owner(said)
    stock = _stock_partner()
    if stock is not None and stock.sold(db, tenant_id, serial_number):
        return Owner.SOLD
    return Owner.LENT


def owed_back(db: Session, row: Ont, service_ref: str, now: datetime) -> None:
    """It left a customer's service, or the service ended: one of ours is on
    the list of what has to come back. A sold one stays theirs, and says so."""
    owner = whose(db, row.tenant_id, row.serial_number)
    if owner is not Owner.LENT:
        row.owner = owner.value
        row.due_back_since = row.due_back_from = None
        return
    row.due_back_since = row.due_back_since or now
    row.due_back_from = service_ref[:200]


def _not_owed(row: Ont) -> None:
    row.due_back_since = row.due_back_from = row.old_device_said = None


def old_device_said(
    db: Session, row: Ont, what: str, service_ref: str, now: datetime
) -> None:
    """What a visit said became of a device. One of ours goes on the list; a
    visit writes nothing off and releases nothing."""
    if whose(db, row.tenant_id, row.serial_number) is not Owner.LENT:
        return
    row.old_device_said = what
    row.due_back_since = row.due_back_since or now
    row.due_back_from = service_ref[:200]
    db.flush()


#: Said where a device stays at the address left.
LEFT_THERE: Final = "Left at the old address"


def left_with_customer(db: Session, tenant_id: UUID, serial_number: str) -> bool:
    """Whether the customer has it: what the visit said, else whether it was
    last taken off because it stayed at the old address."""
    row = db.scalar(
        select(Ont).where(
            Ont.tenant_id == tenant_id, Ont.serial_number == serial_number
        )
    )
    if row is None:
        return False
    if row.old_device_said is not None:
        return row.old_device_said in ("left", "kept_by_customer")
    said = db.scalar(
        select(PonEvent.evidence_ref)
        .where(
            PonEvent.tenant_id == tenant_id,
            PonEvent.aggregate_ref == f"ont:{row.id}",
            PonEvent.event_type == "ont_taken_back",
        )
        .order_by(PonEvent.occurred_at.desc())
        .limit(1)
    )
    return said == LEFT_THERE


def taken_off(
    db: Session, tenant_id: UUID, since_before: datetime, since_after: datetime
) -> list[tuple[str, str]]:
    """``(service, serial)`` of devices taken off a service that did not end,
    due back since within the two times. Ended services are followed by who
    keeps them."""
    found = db.execute(
        select(Ont.due_back_from, Ont.serial_number)
        .where(
            Ont.tenant_id == tenant_id,
            Ont.service_ended_at.is_(None),
            Ont.due_back_from.is_not(None),
            Ont.due_back_since <= since_before,
            Ont.due_back_since > since_after,
            # with the installer: the customer is not asked for it
            or_(Ont.old_device_said.is_(None), Ont.old_device_said != "taken_along"),
        )
        .order_by(Ont.due_back_since)
    )
    return [(str(ref), str(serial)) for ref, serial in found]


def not_coming_back(
    ctx: ListContext, *, ont_id: UUID, reason: str, proof: Any = None
) -> None:
    """A person says a device of ours will not come back. It leaves the list,
    is never given out again, and stock closes it. Nothing is charged here:
    where the customer pays, the device is marked for staff to invoice."""
    row = _held(ctx.db, ctx.tenant_id, ont_id)
    ours = whose(ctx.db, ctx.tenant_id, row.serial_number) is Owner.LENT
    if row.due_back_since is None or not ours:
        raise NothingOwed("this device does not have to come back")
    why = _clean(reason, "reason")[:240]
    if OntState(row.state) in _WITH_A_CUSTOMER:
        take_back_ont(
            ctx.db,
            tenant_id=ctx.tenant_id,
            ont_id=ont_id,
            reason=why,
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    row.to_charge = bool(_CHARGED) and _CHARGED[0](ctx.db, ctx.tenant_id)
    row.state = OntState.RETIRED.value
    row.retired_on = company_day(ctx.db, ctx.tenant_id, ctx.now)
    row.service_ended_at = None
    row.due_back_since = None
    stock = _stock_partner()
    if stock is not None:
        stock.lost(ctx, row.serial_number, why, proof=proof)
    _event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        aggregate_ref=f"ont:{row.id}",
        event_type="ont_not_coming_back",
        evidence_ref=why,
        payload={"by": ctx.actor_id, "to_charge": str(row.to_charge).lower()},
        occurred_at=ctx.now,
    )
    ctx.db.flush()


#: Who charges for a device that stays away, if anybody does. Its entry's target
#: has ``price(ctx, serial_number, service_ref) -> DeviceCharge``,
#: ``raise_charge(ctx, row) -> reference``, ``take_back(ctx, row)`` and
#: ``stands(ctx, row) -> bool``; each holds the account before it reads money.
DEVICE_CHARGE: Final = "pon_access.device_charge"


class NothingToCharge(ValueError):
    """Not marked to be charged for, charged already, or nobody charges."""


def _charging() -> Any:
    try:
        entries = active_contributions(DEVICE_CHARGE)
    except ContributionError:
        return None
    return entries[0].target if entries else None  # type: ignore[attr-defined]


def _charge_stands(ctx: ListContext, row: Ont, charging: Any) -> bool:
    """One charge at a time: one credited, voided or withdrawn since, also on
    the invoice's own buttons, is taken back and a new one may follow."""
    if row.charged_at is None or row.charge_taken_back_at is not None:
        return False
    return charging is None or charging.stands(ctx, row)


def charge_for(ctx: ListContext, *, ont_id: UUID) -> None:
    """A person's press: nothing is ever charged by itself."""
    row = _held(ctx.db, ctx.tenant_id, ont_id)
    charging = _charging()
    if charging is None or not row.to_charge or _charge_stands(ctx, row, charging):
        raise NothingToCharge("nothing to charge for this device")
    if not (_CHARGED and _CHARGED[0](ctx.db, ctx.tenant_id)):
        raise NothingToCharge("charging for devices is switched off")
    price = charging.price(ctx, row.serial_number, row.due_back_from or "")
    row.charge_amount, row.charge_currency = price.amount, price.currency
    row.charge_tax, row.charge_includes_tax = price.tax_category, price.includes_tax
    row.charge_account = price.billing_account_id
    row.charged_at, row.charge_taken_back_at = ctx.now, None
    row.charge_ref = None
    ctx.db.flush()
    row.charge_ref = str(charging.raise_charge(ctx, row))[:120]
    _event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        aggregate_ref=f"ont:{row.id}",
        event_type="ont_charged_for",
        evidence_ref=row.charge_ref,
        payload={"by": ctx.actor_id, "amount": str(row.charge_amount)},
        occurred_at=ctx.now,
    )
    ctx.db.flush()


def nothing_to_charge(ctx: ListContext, *, ont_id: UUID) -> None:
    """Invoiced by hand, or not to be charged after all: the mark is taken off."""
    row = _held(ctx.db, ctx.tenant_id, ont_id)
    if not row.to_charge or _charge_stands(ctx, row, _charging()):
        raise NothingToCharge("this device isn't marked to be charged for")
    row.to_charge = False
    _event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        aggregate_ref=f"ont:{row.id}",
        event_type="ont_charge_not_due",
        evidence_ref=row.serial_number,
        payload={"by": ctx.actor_id},
        occurred_at=ctx.now,
    )
    ctx.db.flush()


def take_charge_back(ctx: ListContext, *, ont_id: UUID) -> None:
    """The device turned up: the charge is taken back, by a press."""
    row = _held(ctx.db, ctx.tenant_id, ont_id)
    charging = _charging()
    if charging is None or row.charged_at is None or row.charge_taken_back_at:
        raise NothingToCharge("there is no charge to take back")
    if row.state == OntState.RETIRED.value:
        raise NothingToCharge("say first that it came back")
    row.charge_taken_back_at = ctx.now
    ctx.db.flush()
    charging.take_back(ctx, row)
    _event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        aggregate_ref=f"ont:{row.id}",
        event_type="ont_charge_taken_back",
        evidence_ref=row.charge_ref or "",
        payload={"by": ctx.actor_id},
        occurred_at=ctx.now,
    )
    ctx.db.flush()


def _held(db: Session, tenant_id: UUID, ont_id: UUID) -> Ont:
    row = db.scalar(
        select(Ont)
        .where(Ont.tenant_id == tenant_id, Ont.id == ont_id)
        .with_for_update()
    )
    if row is None:
        raise PonAccessNotFound("ONT not found")
    return row


def _end_service(
    db: Session, tenant_id: UUID, row: Ont, now: datetime
) -> dict[str, str]:
    """The device leaves the customer's service. What was set on it stays, dated
    and under their name. Returns how it was put in, for the history."""
    was = str(row.service_subject_ref)
    for wish in db.scalars(
        select(DesiredService).where(
            DesiredService.tenant_id == tenant_id,
            DesiredService.ont_id == row.id,
            DesiredService.ended_at.is_(None),
        )
    ):
        wish.ended_at = now
        wish.service_subject_ref = was
    put_in = {
        name: value.isoformat() if isinstance(value, datetime) else str(value)
        for name in (
            "service_subject_ref",
            "assignment_ref",
            "commissioned_at",
            "commissioned_profile_code",
            "desired_config_ref",
            "operation_ref",
        )
        if (value := getattr(row, name)) is not None
    }
    row.commissioned_at = row.commissioned_profile_code = None
    row.desired_config_ref = row.operation_ref = None
    return put_in


def take_back_ont(
    db: Session,
    *,
    tenant_id: UUID,
    ont_id: UUID,
    reason: str,
    actor_ref: str,
    now: datetime,
    announce: bool = True,
) -> OntSnapshot:
    """Taken off its customer's service: moved, to be returned or replaced.
    Nothing is reset until it is received back. ``announce``: a swap says its
    own event instead."""
    row = _held(db, tenant_id, ont_id)
    if OntState(row.state) not in _WITH_A_CUSTOMER:
        raise NotWithCustomer("this device isn't with a customer")
    _hand_over().release(
        db, tenant_id, row.serial_number, str(row.service_subject_ref), now
    )
    put_in = _end_service(db, tenant_id, row, now)
    if announce:
        _tell_taken_off(db, row, str(row.service_subject_ref))
    owed_back(db, row, str(row.service_subject_ref), now)
    row.service_subject_ref = row.assignment_ref = None
    row.state = OntState.ADMITTED.value
    # it was the last customer's: kept in the history, not on the device
    came_from = {
        name: str(getattr(row, name))
        for name in ("visit_id", "order_id")
        if getattr(row, name) is not None
    }
    row.visit_id = row.visit_name = row.order_id = row.order_name = None
    _event(
        db,
        tenant_id=tenant_id,
        aggregate_ref=f"ont:{row.id}",
        event_type="ont_taken_back",
        evidence_ref=_clean(reason, "reason")[:240],
        payload={"by": actor_ref, **put_in, **came_from},
        occurred_at=now,
    )
    db.flush()
    return _ont_snapshot(row)


def receive_ont_back(
    db: Session,
    *,
    tenant_id: UUID,
    ont_id: UUID,
    actor_ref: str,
    now: datetime,
) -> OntSnapshot:
    """The device is in our hands again: now it is cleared and reset."""
    row = _held(db, tenant_id, ont_id)
    if OntState(row.state) not in (OntState.ADMITTED, OntState.RETIRED):
        raise StillWithCustomer("take it off its customer's service first")
    if OntState(row.state) is OntState.RETIRED:  # it came back after all
        row.state = OntState.ADMITTED.value
        row.retired_on = None
        row.to_charge = False
    _hand_over().receive(db, tenant_id, row.serial_number, now)
    row.service_ended_at = None
    _not_owed(row)
    _event(
        db,
        tenant_id=tenant_id,
        aggregate_ref=f"ont:{row.id}",
        event_type="ont_received_back",
        evidence_ref=row.serial_number,
        payload={"by": actor_ref},
        occurred_at=now,
    )
    db.flush()
    for told in followers(DEVICE_RECEIVED):
        told(db, tenant_id, row.serial_number)
    return _ont_snapshot(row)


class NotReceivedBack(StillWithCustomer):
    """Taken off its service and not in our hands yet."""


class PortRetired(PonAccessConflict):
    """Its PON port is retired: that one is brought back first."""


def _not_back(db: Session, tenant_id: UUID, row: Ont) -> bool:
    """By the service's end here, or by the device's keeper, which knows of one
    taken off by hand."""
    if row.service_ended_at:
        return True
    held = _hand_over().custody(db, tenant_id, [row.serial_number])
    return held.get(row.serial_number.strip().upper()) == "off_service"


def scrap_ont(
    db: Session,
    *,
    tenant_id: UUID,
    ont_id: UUID,
    reason: str,
    actor_ref: str,
    now: datetime,
) -> OntSnapshot:
    """A device in our hands that will not be used again. It stays, with what
    it served."""
    row = _held(db, tenant_id, ont_id)
    if OntState(row.state) is OntState.RETIRED:
        raise PonAccessConflict("this device is scrapped already")
    if OntState(row.state) is not OntState.ADMITTED:
        raise StillWithCustomer("take it off its customer's service first")
    if _not_back(db, tenant_id, row):
        raise NotReceivedBack("receive it back first, or record it as lost")
    row.state = OntState.RETIRED.value
    _event(
        db,
        tenant_id=tenant_id,
        aggregate_ref=f"ont:{row.id}",
        event_type="ont_scrapped",
        evidence_ref=_clean(reason, "reason")[:240],
        payload={"by": actor_ref},
        occurred_at=now,
    )
    db.flush()
    return _ont_snapshot(row)


def lose_ont(
    db: Session,
    *,
    tenant_id: UUID,
    ont_id: UUID,
    reason: str,
    actor_ref: str,
    now: datetime,
) -> OntSnapshot:
    """Taken off its service and not coming back. Its keeper still has it as
    out, so it is handed to nobody; found again, it is unmarked and then
    received back."""
    row = _held(db, tenant_id, ont_id)
    if OntState(row.state) is not OntState.ADMITTED or not _not_back(
        db, tenant_id, row
    ):
        raise PonAccessConflict("only a device still to come back can be lost")
    row.state = OntState.RETIRED.value
    _event(
        db,
        tenant_id=tenant_id,
        aggregate_ref=f"ont:{row.id}",
        event_type="ont_lost",
        evidence_ref=_clean(reason, "reason")[:240],
        payload={"by": actor_ref},
        occurred_at=now,
    )
    db.flush()
    return _ont_snapshot(row)


def unscrap_ont(
    db: Session, *, tenant_id: UUID, ont_id: UUID, actor_ref: str, now: datetime
) -> OntSnapshot:
    """Marked scrapped by mistake: it is admitted again, unless its port has
    been retired since."""
    row = _held(db, tenant_id, ont_id)
    if OntState(row.state) is not OntState.RETIRED or row.retired_on is not None:
        raise PonAccessConflict("this device isn't scrapped")
    if row.pon_port_id is not None:
        port = db.scalar(
            select(PonPort).where(
                PonPort.tenant_id == tenant_id, PonPort.id == row.pon_port_id
            )
        )
        if port is not None and port.retired_on is not None:
            raise PortRetired("bring its PON port back first")
    row.state = OntState.ADMITTED.value
    _event(
        db,
        tenant_id=tenant_id,
        aggregate_ref=f"ont:{row.id}",
        event_type="ont_unscrapped",
        evidence_ref=row.serial_number,
        payload={"by": actor_ref},
        occurred_at=now,
    )
    db.flush()
    return _ont_snapshot(row)


def correct_ont_assignment(
    db: Session,
    *,
    tenant_id: UUID,
    ont_id: UUID,
    service_subject_ref: str,
    assignment_ref: str,
    reason: str,
    actor_ref: str,
    now: datetime,
) -> OntSnapshot:
    """It was recorded against the wrong customer. Nothing is reset."""
    row = _held(db, tenant_id, ont_id)
    if OntState(row.state) not in _WITH_A_CUSTOMER:
        raise NotWithCustomer("this device isn't with a customer")
    why = _clean(reason, "reason")[:240]
    subject = _clean(service_subject_ref, "service subject reference")
    _hand_over().correct(db, tenant_id, row.serial_number, subject)
    put_in = _end_service(db, tenant_id, row, now)
    if row.service_subject_ref != subject:
        _tell_taken_off(db, row, str(row.service_subject_ref))
        row.service_ended_at = None
        _not_owed(row)
    row.service_subject_ref = subject
    row.assignment_ref = _clean(assignment_ref, "assignment reference")
    row.state = OntState.ASSIGNED.value
    _event(
        db,
        tenant_id=tenant_id,
        aggregate_ref=f"ont:{row.id}",
        event_type="ont_assignment_corrected",
        evidence_ref=why,
        payload={
            "by": actor_ref,
            "service_subject_ref": row.service_subject_ref,
            **{f"before_{name}": value for name, value in put_in.items()},
        },
        occurred_at=now,
    )
    db.flush()
    return _ont_snapshot(row)


def replace_ont(
    db: Session,
    *,
    tenant_id: UUID,
    old_id: UUID,
    new: AssignOnt,
    reason: str,
    actor_ref: str,
    now: datetime,
) -> OntSnapshot:
    """One customer's device for another: the old one is taken back and the new
    one, which must be clear, is assigned. Both or neither."""
    made = assign_ont(db, tenant_id=tenant_id, command=new)
    old = take_back_ont(
        db,
        tenant_id=tenant_id,
        ont_id=old_id,
        reason=reason,
        actor_ref=actor_ref,
        now=now,
        announce=False,
    )
    _device_actions().carry(db, tenant_id, old.serial_number, made.serial_number, now)
    enqueue_event(
        db,
        tenant_id=tenant_id,
        event_type=SWAPPED_EVENT,
        payload={
            "service_ref": new.service_subject_ref,
            "old_device_id": str(old.id),
            "old_serial_number": old.serial_number,
            "new_device_id": str(made.id),
            "new_serial_number": made.serial_number,
        },
    )
    return made


def swap_device(
    db: Session,
    *,
    tenant_id: UUID,
    old_id: UUID,
    serial_number: str,
    reason: str,
    actor_ref: str,
    now: datetime,
) -> OntSnapshot:
    """The customer's device for the one with this serial number, on the same
    service."""
    old = _held(db, tenant_id, old_id)
    if OntState(old.state) not in _WITH_A_CUSTOMER:
        raise NotWithCustomer("this device isn't with a customer")
    new = db.scalar(
        select(Ont).where(
            Ont.tenant_id == tenant_id,
            Ont.serial_number == _clean(serial_number, "serial number").upper(),
        )
    )
    if new is None or new.id == old_id:
        raise PonAccessNotFound("record the new device first")
    return replace_ont(
        db,
        tenant_id=tenant_id,
        old_id=old_id,
        new=AssignOnt(
            ont_id=new.id,
            expected=OntState(new.state),
            service_subject_ref=str(old.service_subject_ref),
            assignment_ref=str(old.assignment_ref),
            assigned_at=now,
        ),
        reason=reason,
        actor_ref=actor_ref,
        now=now,
    )


def _refused_hand_out(db: Session, tenant_id: UUID, serial_number: str) -> str:
    """Why another module says this device is not free to give, or ""."""
    try:
        checks = active_contributions(HAND_OUT_CHECK)
    except ContributionError:
        return "It cannot be asked whether this device is free to give."
    for check in checks:
        why = check.ask(  # type: ignore[attr-defined]
            db, tenant_id=tenant_id, serial_number=serial_number
        )
        if why:
            return str(why)
    return ""


def _held_from(
    db: Session, tenant_id: UUID, serial_number: str, subject: str, command: AssignOnt
) -> str:
    """Why whatever keeps the device's facts says no, or "". One that can't
    answer is a no, and one that is switched off is named."""
    keeper = _hand_over_entry()
    target = _NothingKept() if keeper is None else keeper.target
    try:
        if target.hand_to(db, tenant_id, serial_number, subject, command.assigned_at):
            return ""
        why = "record it as received back, and see its reset confirmed, first"
    except Exception:
        # a fault of the keeper must not look like a device that isn't free
        _LOG.exception("the device's keeper could not be asked")
        why = "it cannot be asked whether this device is free to give"
    holder = held_by(HAND_OVER_POINT, keeper)
    return f"{why}. {holder}" if holder else why


class HasADevice(PonAccessConflict):
    """The service has a device already: swap it instead."""


class ServiceEnded(PonAccessConflict):
    """Nothing is given to a service that has ended."""


def _has_ended(db: Session, tenant_id: UUID, ref: str) -> bool:
    """As whoever keeps the services says it (D-1436)."""
    from dotmac_pon_access.jobs import ENDED_SERVICES_POINT

    return any(
        ref in entry.target.ended(db, tenant_id, [ref])  # type: ignore[attr-defined]
        for entry in active_contributions(ENDED_SERVICES_POINT)
    )


def give_to_service(
    db: Session,
    *,
    tenant_id: UUID,
    ont_id: UUID,
    service_ref: str,
    now: datetime,
) -> OntSnapshot:
    """A customer's first device for a service. Lent unless an order's line
    sold it (`whose`); nothing is booked here: stock and cost leave with the
    visit's material line."""
    row = _held(db, tenant_id, ont_id)
    if _has_ended(db, tenant_id, service_ref):
        raise ServiceEnded("this service has ended")
    if db.scalar(
        select(Ont.id).where(
            Ont.tenant_id == tenant_id,
            Ont.id != ont_id,
            Ont.service_subject_ref == service_ref,
        )
    ):
        raise HasADevice("this service has a device")
    made = assign_ont(
        db,
        tenant_id=tenant_id,
        command=AssignOnt(
            ont_id=ont_id,
            expected=OntState(row.state),
            service_subject_ref=service_ref,
            assignment_ref=f"given:{ont_id}:{now.isoformat()}",
            assigned_at=now,
        ),
    )
    enqueue_event(
        db,
        tenant_id=tenant_id,
        event_type=GIVEN_EVENT,
        payload={
            "service_ref": service_ref,
            "device_id": str(made.id),
            "serial_number": made.serial_number,
        },
    )
    return made


def assign_ont(db: Session, *, tenant_id: UUID, command: AssignOnt) -> OntSnapshot:
    row = db.scalar(
        select(Ont)
        .where(Ont.tenant_id == tenant_id, Ont.id == command.ont_id)
        .with_for_update()
    )
    if row is None:
        raise PonAccessNotFound("ONT not found")
    if OntState(row.state) is not command.expected:
        raise PonAccessConflict("ONT assignment state changed")
    if command.expected is not OntState.ADMITTED:
        raise PonAccessConflict("only an admitted ONT can be assigned")
    subject = _clean(command.service_subject_ref, "service subject reference")
    if why := _refused_hand_out(db, tenant_id, row.serial_number):
        raise NotCleared(why)
    if why := _held_from(db, tenant_id, row.serial_number, subject, command):
        raise NotCleared(why)
    row.service_subject_ref = subject
    row.service_ended_at = None
    _not_owed(row)
    row.assignment_ref = _clean(command.assignment_ref, "assignment reference")
    row.state = OntState.ASSIGNED.value
    _event(
        db,
        tenant_id=tenant_id,
        aggregate_ref=f"ont:{row.id}",
        event_type="ont_assigned",
        evidence_ref=row.assignment_ref,
        payload={"service_subject_ref": row.service_subject_ref},
        occurred_at=command.assigned_at,
    )
    db.flush()
    return _ont_snapshot(row)


def commission_ont(
    db: Session, *, tenant_id: UUID, command: CommissionOnt
) -> CommissioningResult:
    row = db.scalar(
        select(Ont)
        .where(Ont.tenant_id == tenant_id, Ont.id == command.ont_id)
        .with_for_update()
    )
    if row is None:
        raise PonAccessNotFound("ONT not found")
    if (
        OntState(row.state) is OntState.COMMISSIONED
        and row.operation_ref == command.operation_ref
        and row.commissioned_profile_code == command.profile_code
        and row.desired_config_ref == command.desired_config_ref
    ):
        return CommissioningResult(
            ont=_ont_snapshot(row),
            profile_code=row.commissioned_profile_code,
            desired_config_ref=row.desired_config_ref,
            operation_ref=row.operation_ref,
            changed=False,
        )
    if OntState(row.state) is not command.expected:
        raise PonAccessConflict("ONT commissioning state changed")
    if command.expected is not OntState.ASSIGNED:
        raise PonAccessConflict("only an assigned ONT can be commissioned")
    row.commissioned_profile_code = _clean(command.profile_code, "profile code")
    row.desired_config_ref = _clean(
        command.desired_config_ref, "desired configuration reference"
    )
    row.operation_ref = _clean(command.operation_ref, "operation reference")
    row.commissioned_at = command.commissioned_at
    row.state = OntState.COMMISSIONED.value
    _event(
        db,
        tenant_id=tenant_id,
        aggregate_ref=f"ont:{row.id}",
        event_type="ont_commissioned",
        evidence_ref=row.operation_ref,
        payload={
            "profile_code": row.commissioned_profile_code,
            "desired_config_ref": row.desired_config_ref,
        },
        occurred_at=command.commissioned_at,
    )
    db.flush()
    return CommissioningResult(
        ont=_ont_snapshot(row),
        profile_code=row.commissioned_profile_code,
        desired_config_ref=row.desired_config_ref,
        operation_ref=row.operation_ref,
        changed=True,
    )


def set_desired_service(
    db: Session, *, tenant_id: UUID, command: SetDesiredService
) -> DesiredServiceSnapshot:
    ont = db.scalar(
        select(Ont)
        .where(Ont.tenant_id == tenant_id, Ont.id == command.ont_id)
        .with_for_update()
    )
    if ont is None:
        raise PonAccessNotFound("ONT not found")
    if OntState(ont.state) in {OntState.DISCOVERED, OntState.RETIRED}:
        raise PonAccessConflict("ONT cannot accept desired service state")
    service_ref = _clean(command.service_ref, "service reference")
    row = db.scalar(
        select(DesiredService)
        .where(
            DesiredService.tenant_id == tenant_id,
            DesiredService.ont_id == ont.id,
            DesiredService.service_ref == service_ref,
            DesiredService.ended_at.is_(None),
        )
        .with_for_update()
    )
    now = datetime.now(UTC)
    if row is None:
        row = DesiredService(
            tenant_id=tenant_id,
            ont_id=ont.id,
            service_ref=service_ref,
            profile_code=_clean(command.profile_code, "profile code"),
            vlan_ref=command.vlan_ref,
            ip_assignment_ref=command.ip_assignment_ref,
            desired_fingerprint=_clean(
                command.desired_fingerprint, "desired fingerprint"
            ),
            state=DesiredConfigState.PENDING.value,
            decision_ref=_clean(command.decision_ref, "decision reference"),
            updated_at=now,
        )
        db.add(row)
    else:
        row.profile_code = _clean(command.profile_code, "profile code")
        row.vlan_ref = command.vlan_ref
        row.ip_assignment_ref = command.ip_assignment_ref
        row.desired_fingerprint = _clean(
            command.desired_fingerprint, "desired fingerprint"
        )
        row.state = DesiredConfigState.PENDING.value
        row.decision_ref = _clean(command.decision_ref, "decision reference")
        row.updated_at = now
    db.flush()
    return _desired_snapshot(row)


def record_pon_observation(
    db: Session, *, tenant_id: UUID, command: RecordPonObservation
) -> UUID:
    source_ref = _clean(command.source_ref, "source reference")
    fingerprint = _clean(command.fingerprint, "fingerprint")
    existing = db.scalar(
        select(PonObservation).where(
            PonObservation.tenant_id == tenant_id,
            PonObservation.source_ref == source_ref,
            PonObservation.fingerprint == fingerprint,
        )
    )
    if existing is not None:
        if (
            existing.subject_ref != command.subject_ref
            or existing.observation_kind != command.observation_kind
            or existing.value != command.value
        ):
            raise PonAccessConflict(
                "observation fingerprint reused with different facts"
            )
        return existing.id
    row = PonObservation(
        tenant_id=tenant_id,
        subject_ref=_clean(command.subject_ref, "observation subject"),
        observation_kind=_clean(command.observation_kind, "observation kind"),
        value=_clean(command.value, "observation value"),
        unit=command.unit,
        source_ref=source_ref,
        observed_at=command.observed_at,
        fingerprint=fingerprint,
    )
    try:
        from dotmac_kernel.db import conflict_savepoint

        with conflict_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        raise PonAccessConflict("observation fingerprint already exists") from exc
    return row.id


def reconcile_pon(
    db: Session, *, tenant_id: UUID, command: ReconcilePon
) -> PonDriftReport:
    row = db.scalar(
        select(DesiredService)
        .where(
            DesiredService.tenant_id == tenant_id,
            DesiredService.ont_id == command.ont_id,
            DesiredService.service_ref == command.service_ref,
            DesiredService.ended_at.is_(None),
        )
        .with_for_update()
    )
    if row is None:
        raise PonAccessNotFound("desired PON service not found")
    observed = _clean(command.observed_fingerprint, "observed fingerprint")
    drifted = row.desired_fingerprint != observed
    row.observed_fingerprint = observed
    row.state = (
        DesiredConfigState.DRIFTED.value
        if drifted
        else DesiredConfigState.APPLIED.value
    )
    row.updated_at = command.observed_at
    reason = "configuration-fingerprint-mismatch" if drifted else None
    db.add(
        PonReconciliation(
            tenant_id=tenant_id,
            desired_service_id=row.id,
            observed_fingerprint=observed,
            evidence_ref=_clean(command.evidence_ref, "reconciliation evidence"),
            drifted=drifted,
            reason_code=reason,
            reconciled_at=command.observed_at,
        )
    )
    if drifted:
        _event(
            db,
            tenant_id=tenant_id,
            aggregate_ref=f"ont:{row.ont_id}",
            event_type="pon_drift_detected",
            evidence_ref=command.evidence_ref,
            payload={"service_ref": row.service_ref},
            occurred_at=command.observed_at,
        )
    db.flush()
    return PonDriftReport(
        desired=_desired_snapshot(row),
        drifted=drifted,
        evidence_ref=command.evidence_ref,
        reason_code=reason,
        reconciled_at=command.observed_at,
    )


def record_backup_evidence(
    db: Session, *, tenant_id: UUID, command: RecordBackupEvidence
) -> BackupEvidence:
    olt = db.scalar(
        select(Olt).where(Olt.tenant_id == tenant_id, Olt.id == command.olt_id)
    )
    if olt is None:
        raise PonAccessNotFound("OLT not found")
    backup_ref = _clean(command.backup_ref, "backup reference")
    existing = db.scalar(
        select(BackupEvidenceRow).where(
            BackupEvidenceRow.tenant_id == tenant_id,
            BackupEvidenceRow.backup_ref == backup_ref,
        )
    )
    if existing is not None:
        if (
            existing.olt_id != command.olt_id
            or existing.configuration_fingerprint != command.configuration_fingerprint
        ):
            raise PonAccessConflict("backup reference reused with different evidence")
        return _backup_snapshot(existing)
    row = BackupEvidenceRow(
        tenant_id=tenant_id,
        olt_id=olt.id,
        backup_ref=backup_ref,
        configuration_fingerprint=_clean(
            command.configuration_fingerprint, "configuration fingerprint"
        ),
        captured_at=command.captured_at,
        source_ref=_clean(command.source_ref, "source reference"),
    )
    try:
        from dotmac_kernel.db import conflict_savepoint

        with conflict_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        raise PonAccessConflict("backup reference already exists") from exc
    return _backup_snapshot(row)


def lookup_olts(
    db: Session, *, tenant_id: UUID, query: OltLookup
) -> tuple[OltSnapshot, ...]:
    statement = select(Olt).where(Olt.tenant_id == tenant_id)
    if query.olt_id is not None:
        statement = statement.where(Olt.id == query.olt_id)
    if query.code is not None:
        statement = statement.where(Olt.code == query.code)
    return tuple(_olt_snapshot(row) for row in db.scalars(statement))


def lookup_pon_ports(
    db: Session, *, tenant_id: UUID, query: PonPortLookup
) -> tuple[PonPortSnapshot, ...]:
    statement = select(PonPort).where(PonPort.tenant_id == tenant_id)
    if query.pon_port_id is not None:
        statement = statement.where(PonPort.id == query.pon_port_id)
    if query.olt_id is not None:
        statement = statement.where(PonPort.olt_id == query.olt_id)
    return tuple(_port_snapshot(row) for row in db.scalars(statement))


def lookup_onts(
    db: Session, *, tenant_id: UUID, query: OntLookup
) -> tuple[OntSnapshot, ...]:
    statement = select(Ont).where(Ont.tenant_id == tenant_id)
    if query.ont_id is not None:
        statement = statement.where(Ont.id == query.ont_id)
    if query.serial_number is not None:
        statement = statement.where(Ont.serial_number == query.serial_number.upper())
    if query.service_subject_ref is not None:
        statement = statement.where(
            Ont.service_subject_ref == query.service_subject_ref
        )
    return tuple(_ont_snapshot(row) for row in db.scalars(statement))


def query_desired_services(
    db: Session, *, tenant_id: UUID, query: DesiredServiceQuery
) -> tuple[DesiredServiceSnapshot, ...]:
    statement = select(DesiredService).where(
        DesiredService.tenant_id == tenant_id,
        DesiredService.ont_id == query.ont_id,
        DesiredService.ended_at.is_(None),
    )
    if query.service_ref is not None:
        statement = statement.where(DesiredService.service_ref == query.service_ref)
    return tuple(_desired_snapshot(row) for row in db.scalars(statement))


#: Customer devices that are not ONTs: recorded, never admitted on a PON port.
OTHER_DEVICE_KINDS = ("router", "radio", "other")


def add_customer_device(
    db: Session,
    *,
    tenant_id: UUID,
    device_kind: str,
    serial_number: str,
    vendor_family: str,
    observed_at: datetime,
) -> UUID:
    if device_kind not in OTHER_DEVICE_KINDS:
        raise PonAccessError("an ONT is admitted on a PON port")
    serial = _clean(serial_number, "serial number").upper()
    held = _retired(db, tenant_id, serial)
    row = held or Ont(tenant_id=tenant_id, serial_number=serial)
    row.device_kind = device_kind
    row.vendor_family = _clean(vendor_family, "vendor family")
    row.pon_port_id = row.registration_ref = None
    row.state = OntState.ADMITTED.value
    row.admitted_at = observed_at
    row.retired_on = None
    from dotmac_kernel.transactions import conflict_savepoint

    try:
        with conflict_savepoint(db):
            db.add(row)
            db.flush()
            _event(
                db,
                tenant_id=tenant_id,
                aggregate_ref=f"ont:{row.id}",
                event_type="customer_device_added"
                if held is None
                else "ont_back_again",
                evidence_ref=row.serial_number,
                payload={"device_kind": device_kind},
                occurred_at=observed_at,
            )
            db.flush()
    except IntegrityError as exc:
        raise PonAccessConflict("that serial number is already recorded") from exc
    return row.id


def revise(
    db: Session,
    *,
    tenant_id: UUID,
    model: type[Olt] | type[PonPort] | type[Ont],
    record_id: UUID,
    changes: Mapping[str, object],
) -> None:
    """Wording only; state, place and identity change through their commands."""
    named = ("visit_id", "visit_name", "order_id", "order_name")
    allowed = {
        Olt: ("name",),
        PonPort: ("label",),
        Ont: ("vendor_family", "owner", *named),
    }[model]
    if refused := sorted(set(changes) - set(allowed)):
        raise PonAccessError(f"{refused} is not changed here")
    row = db.scalar(
        select(model)
        .where(model.tenant_id == tenant_id, model.id == record_id)
        .with_for_update()
    )
    if row is None:
        raise PonAccessNotFound("record not found")
    for name, value in changes.items():
        if name == "owner":
            value = str(value) if value else None
        elif name not in named:
            value = _clean(str(value), name)
        setattr(row, name, value)
    if "owner" in changes and isinstance(row, Ont):
        if row.owner in (Owner.SOLD.value, Owner.OWN.value):
            _not_owed(row)
        elif row.service_ended_at is not None and row.due_back_since is None:
            row.due_back_since = row.service_ended_at
            row.due_back_from = row.service_subject_ref
    db.flush()
    _event(
        db,
        tenant_id=tenant_id,
        aggregate_ref=f"{model.__tablename__}:{record_id}",
        event_type="wording_changed",
        evidence_ref=str(record_id),
        payload={"fields": ",".join(sorted(changes))},
        occurred_at=datetime.now(UTC),
    )
    db.flush()


def _serial_of(ctx: ListContext, ont_id: UUID) -> str:
    row = ctx.db.scalar(
        select(Ont.serial_number).where(
            Ont.tenant_id == ctx.tenant_id, Ont.id == ont_id
        )
    )
    if row is None:
        raise PonAccessNotFound("record not found")
    return row


def device_holder(ctx: ListContext, *, ont_id: UUID) -> tuple[str, str]:
    return _hand_over().holder(ctx, _serial_of(ctx, ont_id))


def restart_device(
    ctx: ListContext, *, ont_id: UUID, what: str, values: Mapping[str, Any]
) -> None:
    _device_actions().restart(ctx, _serial_of(ctx, ont_id), what, values)


def look_at_device(ctx: ListContext, *, ont_id: UUID) -> None:
    _device_actions().look(ctx, _serial_of(ctx, ont_id))


def cleared_by_hand(ctx: ListContext, *, ont_id: UUID, reason: str) -> None:
    """A device that could not be reset from here was looked at and reset."""
    row = _held(ctx.db, ctx.tenant_id, ont_id)
    if not _device_actions().cleared(ctx, row.serial_number, reason):
        raise NothingToLookAt("this device is not waiting to be looked at")


def hand_out_state(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: object
) -> dict[UUID, str]:
    """Where each device's clearing stands, for the list and the record page."""
    held = dict(
        db.execute(
            select(Ont.id, Ont.serial_number).where(
                Ont.tenant_id == scope.tenant_id, Ont.id.in_(list(ids))
            )
        ).all()
    )
    try:
        states = _hand_over().custody(db, scope.tenant_id, list(held.values()))
    except PonAccessConflict:
        return {}
    return {
        ont_id: states[serial.upper()]
        for ont_id, serial in held.items()
        if serial.upper() in states
    }


def cable_end(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: object
) -> dict[UUID, str]:
    """The fibre end each customer device hangs on, through its PON port."""
    rows = db.execute(
        select(Ont.id, PonPort.fiber_endpoint_ref)
        .join(PonPort, PonPort.id == Ont.pon_port_id)
        .where(
            Ont.tenant_id == scope.tenant_id,
            PonPort.tenant_id == scope.tenant_id,
            Ont.id.in_(list(ids)),
        )
    )
    return {ont_id: end for ont_id, end in rows if end}


__all__ = [
    "HandOver",
    "PonAccessConflict",
    "PonAccessError",
    "PonAccessNotFound",
    "admit_ont",
    "assign_ont",
    "commission_ont",
    "correct_ont_assignment",
    "lookup_olts",
    "lookup_onts",
    "lookup_pon_ports",
    "may_send",
    "query_desired_services",
    "receive_ont_back",
    "reconcile_pon",
    "record_backup_evidence",
    "record_pon_observation",
    "register_olt",
    "register_pon_port",
    "replace_ont",
    "set_desired_service",
    "take_back_ont",
]
