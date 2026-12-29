"""Customer signal on an OLT: read only, on a schedule that starts off.

The device list belongs to whoever keeps them (``network_control.signals``).
Its target has:

- ``ports(db, tenant_id, device_ref) -> [(port, serials)]``
- ``read_at(db, tenant_id, device_ref) -> datetime | None``
- ``longest_unasked(db, tenant_id, serials) -> serials``
- ``keep(db, tenant_id, device_ref, states, levels, now)``
- ``latest(db, tenant_id, since) -> [(olt, port, serial, state, level | None)]``

One alarm is opened for a port gone dark, and one for each weak device; a single
device without light is most often a customer's own power and opens none.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.app_keys import outside_paused
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_network_control import kinds, settings, tasks
from dotmac_network_control.models import Custody, DeviceAccess

SIGNALS: Final = "network_control.signals"
ONLINE: Final = "online"


def _number(db: Session, tenant_id: UUID, spec: Any) -> int:
    return int(
        resolve_value(db, settings.NETWORK_DOMAIN, spec.key, tenant_id=tenant_id)
    )


def _partners() -> list[Any]:
    try:
        return [entry.target for entry in active_contributions(SIGNALS)]
    except ContributionError:
        return []


class SignalTroubles:
    """What is failing now, for the alarms."""

    def rising(self, db: Session, tenant_id: UUID) -> list[str]:
        minutes = _number(db, tenant_id, settings.SIGNAL_MINUTES)
        if not minutes:
            return []
        # a reading missed twice says nothing any more
        since = datetime.now(UTC) - timedelta(minutes=3 * minutes)
        ports: dict[tuple[str, str], list[tuple[str, str, float | None]]] = {}
        for partner in _partners():
            for olt, port, serial, state, level in partner.latest(db, tenant_id, since):
                ports.setdefault((olt, port), []).append((serial, state, level))
        return judged(
            ports,
            weak=_number(db, tenant_id, settings.WEAK_SIGNAL_DBM),
            percent=_number(db, tenant_id, settings.DARK_PERCENT),
            least=_number(db, tenant_id, settings.DARK_LEAST),
        )


def judged(
    ports: dict[tuple[str, str], list[tuple[str, str, float | None]]],
    *,
    weak: int,
    percent: int,
    least: int,
) -> list[str]:
    """One name for each dark port and each weak device. The names hold no
    reading, so that an alarm stays the same while its cause does."""
    found: list[str] = []
    for (olt, port), held in ports.items():
        dark = sum(state != ONLINE for _, state, _ in held)
        if dark >= least and dark * 100 >= percent * len(held):
            found.append(f"Customers without light on {olt}, port {port}")
            continue
        found += [
            f"Weak signal at device {serial}"
            for serial, state, level in held
            if state == ONLINE and level is not None and level < weak
        ]
    return found


def _read_olt(
    sessions: Any,
    carrier: Any,
    partner: Any,
    tenant_id: UUID,
    device: tuple[str, str, str | None],
    now: datetime,
) -> bool:
    device_ref, connection, address = device
    base = {"device_address": address} if address else {}
    with sessions.transaction() as db:
        every = _number(db, tenant_id, settings.SIGNAL_MINUTES)
        before = partner.read_at(db, tenant_id, device_ref)
        if before is not None:
            before = before if before.tzinfo else before.replace(tzinfo=UTC)
            if before > now - timedelta(minutes=every):
                return False
        ports = partner.ports(db, tenant_id, device_ref)

    def ask(capability: str, **more: object) -> Any:
        return carrier.read(
            sessions.transaction, tenant_id, connection, capability, {**base, **more}
        )

    states: dict[str, str] = {}
    refs: dict[str, str] = {}
    for port, serials in ports:
        try:
            listed = ask("olt.ont.list.v1", port=port).get("onts") or {}
        except LookupError:
            continue
        if not listed.get("readable"):
            continue
        wanted = {serial.upper() for serial in serials}
        for entry in listed.get("value") or ():
            serial = str(entry.get("serial", "")).upper()
            if serial in wanted:
                states[serial] = str(entry.get("run_state", ""))
                refs[serial] = str(entry.get("ref", ""))
    if not states:
        return False
    with sessions.transaction() as db:
        online = [serial for serial, state in states.items() if state == ONLINE]
        most = _number(db, tenant_id, settings.SIGNAL_LEVELS_PER_RUN)
        due = partner.longest_unasked(db, tenant_id, online)[:most]
    levels: dict[str, float | None] = {}
    for serial in due:
        try:
            said = ask("olt.ont.read.v1", ont=refs[serial], parts=["optical"])
        except LookupError:
            continue
        value = (said.get("optical") or {}).get("value") or {}
        level = value.get("rx_dbm")
        levels[serial] = float(level) if isinstance(level, int | float) else None
    with sessions.transaction() as db:
        partner.keep(db, tenant_id, device_ref, states, levels, now)
    return True


def read_signals(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        if outside_paused(db):  # held, and nothing counted (D-1558)
            return JobOutcome(detail="outside_paused", counters={})
    carrier, partners = tasks.carrier(), _partners()
    if carrier is None or not partners:
        return JobOutcome(detail="no way to the devices is installed", counters={})
    with sessions.transaction() as db:
        if not _number(db, tenant_id, settings.SIGNAL_MINUTES):
            return JobOutcome(detail="signal is not read", counters={})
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
    now = datetime.now(UTC)
    read = sum(
        _read_olt(sessions, carrier, partner, tenant_id, device, now)
        for device in olts
        for partner in partners
    )
    return JobOutcome(detail=f"read {read}", counters={"read": read})


__all__ = ["SIGNALS", "SignalTroubles", "judged", "read_signals"]
