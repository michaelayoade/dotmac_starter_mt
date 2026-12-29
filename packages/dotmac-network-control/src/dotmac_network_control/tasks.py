"""The job that looks at devices and carries approved changes out."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel import record_actions
from dotmac_kernel.app_keys import outside_paused
from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.lists import ListContext
from dotmac_kernel.module_choice import owing, switched_off
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_network_control import (
    acts,
    checks,
    configs,
    desired,
    firmware,
    kinds,
    peers,
    presets,
)
from dotmac_network_control.models import Custody, DeviceAccess

_CARRIER: list[desired.Carrier] = []


def install_carrier(carrier: desired.Carrier) -> None:
    """The application's way to the devices. Without one, nothing is sent."""
    _CARRIER[:] = [carrier]


class HandOver:
    """For whatever gives devices to customers. It reaches that module through
    the points ``pon_access.hand_over`` and ``pon_access.device_actions``."""

    def release(
        self,
        db: Session,
        tenant_id: UUID,
        device_ref: str,
        holder: str,
        now: datetime,
    ) -> None:
        # with this module off too: what comes off a service is never lost,
        # also a device that had no record here
        with owing("network_control"):
            desired.release(
                db,
                _CARRIER[0] if _CARRIER else None,
                tenant_id=tenant_id,
                device_ref=device_ref,
                holder=holder,
                now=now,
            )
            db.flush()

    def receive(
        self, db: Session, tenant_id: UUID, device_ref: str, now: datetime
    ) -> None:
        with owing("network_control"):
            desired.receive(db, tenant_id=tenant_id, device_ref=device_ref, now=now)

    def correct(
        self, db: Session, tenant_id: UUID, device_ref: str, holder: str
    ) -> None:
        desired.correct(
            db,
            _CARRIER[0] if _CARRIER else None,
            tenant_id=tenant_id,
            device_ref=device_ref,
            holder=holder,
        )

    def hand_to(
        self,
        db: Session,
        tenant_id: UUID,
        device_ref: str,
        holder: str,
        now: datetime,
    ) -> bool:
        return desired.hand_to(
            db, tenant_id=tenant_id, device_ref=device_ref, holder=holder, now=now
        )

    def carry(
        self,
        db: Session,
        tenant_id: UUID,
        old_ref: str,
        new_ref: str,
        now: datetime,
    ) -> None:
        desired.carry_wifi(
            db, tenant_id=tenant_id, old_ref=old_ref, new_ref=new_ref, now=now
        )

    def custody(
        self, db: Session, tenant_id: UUID, device_refs: Sequence[str]
    ) -> dict[str, str]:
        """Device reference (upper case) to where its clearing stands."""
        return desired.custody_of(db, tenant_id, device_refs)

    def holder(self, ctx: ListContext, device_ref: str) -> tuple[str, str]:
        """Whose device a factory reset would hit."""
        access_id = desired.access_id_of(ctx.db, ctx.tenant_id, device_ref)
        return acts.holder(ctx, acts.access_of(ctx, access_id))

    def restart(
        self,
        ctx: ListContext,
        device_ref: str,
        what: str,
        values: Mapping[str, Any],
    ) -> None:
        access_id = desired.access_id_of(ctx.db, ctx.tenant_id, device_ref)
        acts.restart(ctx, access_id, what, values)

    def look(self, ctx: ListContext, device_ref: str) -> None:
        acts.look(ctx, desired.access_id_of(ctx.db, ctx.tenant_id, device_ref))

    def cleared(self, ctx: ListContext, device_ref: str, reason: str) -> bool:
        """A person looked at a device and reset it. Whether it was waiting for
        that; the right to say so is the record's own."""
        access_id = desired.waiting_for_a_person(ctx.db, ctx.tenant_id, device_ref)
        if access_id is None:
            return False
        record_actions.carry_out(
            ctx,
            DeviceAccess,
            "cleared",
            access_id,
            key=Key("form", f"{ctx.key or uuid4()}:{access_id}"),
            reason=reason,
        )
        return True


#: Its entries' targets have ``found(db, tenant_id, device_ref, entries, now)``.
FOUND_DEVICES: Final = "network_control.found_devices"


def find_new_devices(sessions: Any, scope: object, context: Any) -> JobOutcome:
    if not _CARRIER:
        return JobOutcome(detail="no way to the devices is installed", counters={})
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        if outside_paused(db):  # held, and nothing counted (D-1558)
            return JobOutcome(detail="outside_paused", counters={})
    try:
        partners = [e.target for e in active_contributions(FOUND_DEVICES)]
    except ContributionError:
        partners = []
    asked = 0
    if partners:
        with sessions.transaction() as db:
            olts = [
                (row.device_ref, row.connection, row.address)
                for row in db.scalars(
                    select(DeviceAccess).where(
                        DeviceAccess.tenant_id == tenant_id,
                        DeviceAccess.device_type.in_(kinds.codes("olt")),
                        DeviceAccess.custody == Custody.OK,
                    )
                )
            ]
        for device_ref, connection, address in olts:
            try:
                answer = _CARRIER[0].read(
                    sessions.transaction,
                    tenant_id,
                    connection,
                    "olt.ont.discovered.v1",
                    {"device_address": address} if address else {},
                )
            except LookupError:
                continue
            onts = answer.get("onts") or {}
            if not onts.get("readable"):
                continue
            asked += 1
            with sessions.transaction() as db:
                for partner in partners:
                    partner.found(  # type: ignore[attr-defined]
                        db,
                        tenant_id,
                        device_ref,
                        onts.get("value") or (),
                        datetime.now(UTC),
                    )
    return JobOutcome(detail=f"asked {asked}", counters={"asked": asked})


def take_configurations(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Keep the configuration of each due router and OLT when it changed."""
    if context.tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        if outside_paused(db):  # held, and nothing counted (D-1558)
            return JobOutcome(detail="outside_paused", counters={})
    if not _CARRIER or not hasattr(_CARRIER[0], "bring"):
        return JobOutcome(detail="no way to the devices is installed", counters={})
    counts = configs.run(
        sessions.transaction,
        _CARRIER[0],  # type: ignore[arg-type]
        context.tenant_id,
        datetime.now(UTC),
    )
    return JobOutcome(
        detail=", ".join(f"{name} {count}" for name, count in counts.items()),
        counters=counts,
    )


def carrier() -> desired.Carrier | None:
    return _CARRIER[0] if _CARRIER else None


def device_run(sessions: Any, scope: object, context: Any) -> JobOutcome:
    if not _CARRIER:
        return JobOutcome(detail="no way to the devices is installed", counters={})
    if context.tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        if outside_paused(db):  # held, and nothing counted (D-1558)
            return JobOutcome(detail="outside_paused", counters={})
    if switched_off("mod_netctrl"):
        with owing("network_control"):
            counts = desired.run_devices(
                sessions.transaction,
                _CARRIER[0],
                context.tenant_id,
                datetime.now(UTC),
                closing_only=True,
            )
        return _outcome(counts)
    counts = desired.run_devices(
        sessions.transaction, _CARRIER[0], context.tenant_id, datetime.now(UTC)
    )
    with sessions.transaction() as db:
        counts["rekeyed"] = peers.wish_due(db, context.tenant_id, datetime.now(UTC))
    counts["firmware"] = firmware.run(
        sessions.transaction, _CARRIER[0], context.tenant_id, datetime.now(UTC)
    )
    counts["presets"] = presets.run(
        sessions.transaction, _CARRIER[0], context.tenant_id, datetime.now(UTC)
    )
    counts["checked"] = checks.run(
        sessions.transaction, _CARRIER[0], context.tenant_id, datetime.now(UTC)
    )
    return _outcome(counts)


def _outcome(counts: dict[str, int]) -> JobOutcome:
    return JobOutcome(
        detail=", ".join(f"{name} {count}" for name, count in counts.items()),
        counters=counts,
    )
