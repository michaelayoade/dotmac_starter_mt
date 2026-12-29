"""What a customer device says of itself: its connected devices, a ping and a
traceroute from it.

Off until the company turns it on, a few an hour for each device. Connected
devices are only read. A ping or traceroute is started by setting values on the
device, so it passes the send gate like any other send.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_network_control import kinds, sending, settings
from dotmac_network_control.models import Custody, DeviceAccess, DeviceRestart

CONNECTED: Final = "connected"
PING: Final = "ping"
TRACE: Final = "traceroute"
CHECKS: Final = (CONNECTED, PING, TRACE)

_TARGET: Final = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.:-]{0,251}[A-Za-z0-9])?")
_MOST: Final = 32
_GIVE_UP: Final = timedelta(minutes=10)

_HOSTS: Final = ("InternetGatewayDevice.LANDevice.1.Hosts.", "Device.Hosts.")
_TOOLS: Final = {
    PING: ("InternetGatewayDevice.IPPingDiagnostics.", "Device.IP.Diagnostics.IPPing."),
    TRACE: (
        "InternetGatewayDevice.TraceRouteDiagnostics.",
        "Device.IP.Diagnostics.TraceRoute.",
    ),
}


#: The prefix through which an IPv6 address stands for any IPv4 one.
_TRANSLATED: Final = ipaddress.ip_network("64:ff9b::/96")


class CheckError(ValueError):
    pass


def _setting(db: Session, tenant_id: UUID, spec: Any) -> Any:
    return resolve_value(db, settings.NETWORK_DOMAIN, spec.key, tenant_id=tenant_id)


def _listed(db: Session, tenant_id: UUID, spec: Any) -> list[str]:
    said = str(_setting(db, tenant_id, spec) or "")
    return [word.strip().lower() for word in said.split(",") if word.strip()]


def allowed_target(db: Session, tenant_id: UUID, target: str) -> bool:
    """A name or address the settings list, or a public address outside your own
    ranges; while those are not filled in, only what is listed. Never a private,
    shared, local or relayed address, listed or not. A name is not looked up
    here: only listed names are taken."""
    listed = target.lower() in _listed(db, tenant_id, settings.DEVICE_CHECK_TARGETS)
    try:
        address = ipaddress.ip_address(target)
    except ValueError:
        return listed
    if (
        not address.is_global
        or address.is_multicast
        or getattr(address, "ipv4_mapped", None)
        or getattr(address, "sixtofour", None)
        or getattr(address, "teredo", None)
        or getattr(address, "is_site_local", False)
        or (address.version == 6 and address in _TRANSLATED)
    ):
        return False
    if listed:
        return True
    try:
        own = [
            ipaddress.ip_network(each, strict=False)
            for each in _listed(db, tenant_id, settings.DEVICE_CHECK_OWN)
        ]
    except ValueError:
        return False  # ranges that can't be read refuse every address
    if not own:
        return False  # ours could be among them
    return not any(address in network for network in own)


def forget_homes(db: Session, tenant_id: UUID, now: datetime) -> None:
    """A list of who is in a customer's home is emptied after a while."""
    days = min(int(_setting(db, tenant_id, settings.DEVICE_HOME_DAYS)), 30)
    for row in db.scalars(
        select(DeviceRestart).where(
            DeviceRestart.tenant_id == tenant_id,
            DeviceRestart.homes.is_not(None),
            DeviceRestart.asked_at < now - timedelta(days=days),
        )
    ):
        row.homes = None


def ask(
    db: Session,
    *,
    tenant_id: UUID,
    access_id: UUID,
    what: str,
    target: str,
    actor_ref: str,
    now: datetime,
    why: str = "",
) -> None:
    if not _setting(db, tenant_id, settings.DEVICE_CHECKS):
        raise CheckError("off")
    access = db.scalar(
        select(DeviceAccess)
        .where(DeviceAccess.tenant_id == tenant_id, DeviceAccess.id == access_id)
        .with_for_update()
    )
    if access is None or access.custody is not Custody.OK:
        raise CheckError("not in service")
    if not kinds.of(access.device_type).home or what not in CHECKS:
        raise CheckError("not this kind of device")
    target, why = target.strip(), why.strip()
    if what == CONNECTED and not why:
        raise CheckError("say why")  # a look into somebody's home
    if what != CONNECTED and not (
        _TARGET.fullmatch(target) and allowed_target(db, tenant_id, target)
    ):
        raise CheckError("not an address or a name")
    mine = (
        DeviceRestart.tenant_id == tenant_id,
        DeviceRestart.access_id == access_id,
    )
    if db.scalar(
        select(DeviceRestart.id).where(
            *mine, DeviceRestart.state.in_(("asked", "waiting"))
        )
    ):
        raise CheckError("one is not finished")
    lately = db.scalar(
        select(func.count())
        .select_from(DeviceRestart)
        .where(
            *mine,
            DeviceRestart.what.in_(CHECKS),
            DeviceRestart.asked_at > now - timedelta(hours=1),
        )
    )
    if int(lately or 0) >= int(_setting(db, tenant_id, settings.DEVICE_CHECKS_HOURLY)):
        raise CheckError("too many in an hour")
    db.add(
        DeviceRestart(
            tenant_id=tenant_id,
            access_id=access_id,
            what=what,
            why=why[:240] or what,
            target=None if what == CONNECTED else target,
            asked_by=actor_ref[:200],
            asked_at=now,
            state="asked",
        )
    )
    db.flush()


def _values(
    open_session: Any,
    carrier: Any,
    tenant_id: UUID,
    connection: str,
    device: str,
    paths: list[str],
    *,
    refresh: bool,
) -> dict[str, Any]:
    said = carrier.read(
        open_session,
        tenant_id,
        connection,
        "acs.parameter.read.v1",
        {"device": device, "paths": paths, "refresh": refresh},
    )
    return {
        path: held.get("value") for path, held in (said.get("values") or {}).items()
    }


def _connected(read: Any) -> str:
    counts = read([f"{root}HostNumberOfEntries" for root in _HOSTS], refresh=True)
    for root in _HOSTS:
        count = str(counts.get(f"{root}HostNumberOfEntries", ""))
        if not count.isdigit():
            continue
        names = ("HostName", "IPAddress", "MACAddress", "PhysAddress")
        rows = range(1, min(int(count), _MOST) + 1)
        paths = [f"{root}Host.{n}.{name}" for n in rows for name in names]
        found = read(paths, refresh=True) if paths else {}
        lines = [f"{count} connected"]
        for n in rows:
            held = [str(found.get(f"{root}Host.{n}.{name}") or "") for name in names]
            if any(held):
                lines.append("  ".join(part for part in held if part))
        return "\n".join(lines)
    raise LookupError("the device lists no connected devices")


def _result(what: str, root: str, read: Any) -> str | None:
    """The lines of a finished diagnostic; ``None`` while the device runs it."""
    state = str(
        read([f"{root}DiagnosticsState"], refresh=True).get(
            f"{root}DiagnosticsState", ""
        )
    )
    if state in ("", "None", "Requested"):
        return None
    if not state.startswith("Complete"):
        return state
    if what == PING:
        names = ("SuccessCount", "FailureCount", "AverageResponseTime")
        found = read([root + name for name in names], refresh=True)
        return "\n".join(f"{name}: {found.get(root + name)}" for name in names)
    count = str(
        read([f"{root}RouteHopsNumberOfEntries"], refresh=True).get(
            f"{root}RouteHopsNumberOfEntries", ""
        )
    )
    hops = range(1, (min(int(count), _MOST) if count.isdigit() else 0) + 1)
    # the two data models name a hop's address differently
    names = ("HopHost", "Host")
    paths = [f"{root}RouteHops.{n}.{name}" for n in hops for name in names]
    found = read(paths, refresh=True) if paths else {}
    said = [
        next(
            (
                str(value)
                for name in names
                if (value := found.get(f"{root}RouteHops.{n}.{name}"))
            ),
            "*",
        )
        for n in hops
    ]
    return "\n".join(f"{n}. {hop}" for n, hop in zip(hops, said, strict=True)) or state


def _end(row: DeviceRestart, state: str, because: str = "", answer: str = "") -> None:
    row.state = state
    row.because = because[:120] or None
    row.answer = answer[:4000] or None


def _start(
    db: Session,
    carrier: Any,
    row: DeviceRestart,
    connection: str,
    device: str,
    root: str,
) -> None:
    tenant_id, command_id = row.tenant_id, f"device-restart:{row.id}"
    capability = "acs.device.change.v1"
    if why := sending.gate(db, tenant_id, connection, capability, command_id):
        return _end(row, "not_sent", why)
    values = {
        f"{root}Host": {"value": str(row.target), "type": "xsd:string"},
        f"{root}DiagnosticsState": {"value": "Requested", "type": "xsd:string"},
    }
    try:
        row.operation_ref = carrier.send(
            db,
            tenant_id,
            connection,
            capability,
            "parameters.set",
            {"device": device, "expect": {}, "set": values},
            command_id,
        )
        row.state = "waiting"
    except ValueError as exc:
        _end(row, "not_sent", str(exc))


def _one(
    open_session: Any, carrier: Any, tenant_id: UUID, row_id: UUID, now: datetime
) -> None:
    with open_session() as db:
        row = db.get(DeviceRestart, row_id)
        access = db.get(DeviceAccess, row.access_id)
        state, what, ref = row.state, row.what, row.operation_ref
        asked_at = row.asked_at
        asked_at = asked_at if asked_at.tzinfo else asked_at.replace(tzinfo=UTC)
        connection, device = access.connection, access.remote_ref
        if state == "asked" and (
            access.custody is not Custody.OK
            or not _setting(db, tenant_id, settings.DEVICE_CHECKS)
        ):
            return _end(row, "not_sent", "checks are off, or the device is gone")
        if state == "asked" and what != CONNECTED:
            # the settings may have changed since it was asked
            if not allowed_target(db, tenant_id, str(row.target)):
                return _end(row, "not_sent", "that target is not allowed")
        if state == "waiting":
            ended = carrier.outcome(db, tenant_id, str(ref))
            if ended in ("refused", "not_sent"):
                return _end(row, ended, carrier.why(db, tenant_id, str(ref)))
            if ended == "waiting":
                return None

    def read(paths: list[str], *, refresh: bool) -> Mapping[str, Any]:
        return _values(
            open_session,
            carrier,
            tenant_id,
            connection,
            device,
            paths,
            refresh=refresh,
        )

    found: str | None = None
    failed = ""
    root = ""
    try:
        if what == CONNECTED:
            found = _connected(read)
        else:
            stored = read(
                [f"{each}DiagnosticsState" for each in _TOOLS[what]], refresh=False
            )
            root = next(
                (each for each in _TOOLS[what] if f"{each}DiagnosticsState" in stored),
                "",
            )
            if not root:
                failed = "the device has no such diagnostic"
            elif state == "waiting":
                found = _result(what, root, read)
    except LookupError:
        failed = "the device did not answer"
    with open_session() as db:
        row = db.get(DeviceRestart, row_id)
        if row.state != state:
            return None
        if found is not None and what == CONNECTED:
            # kept apart: read with its own right, and not for long
            row.homes = found[:4000]
            _end(row, "done")
        elif found is not None:
            _end(row, "done", answer=found)
        elif state == "asked" and what != CONNECTED and root and not failed:
            _start(db, carrier, row, connection, device, root)
        elif state == "asked":
            _end(row, "not_sent", failed)
        elif now - asked_at > _GIVE_UP:
            _end(row, "unknown", failed or "no result in time")


def run(open_session: Any, carrier: Any, tenant_id: UUID, now: datetime) -> int:
    with open_session() as db:
        due = list(
            db.scalars(
                select(DeviceRestart.id)
                .where(
                    DeviceRestart.tenant_id == tenant_id,
                    DeviceRestart.what.in_(CHECKS),
                    DeviceRestart.state.in_(("asked", "waiting")),
                )
                .order_by(DeviceRestart.asked_at)
                .limit(20)
            )
        )
    with open_session() as db:
        forget_homes(db, tenant_id, now)
    for row_id in due:
        _one(open_session, carrier, tenant_id, row_id, now)
    return len(due)


__all__ = ["CHECKS", "CONNECTED", "PING", "TRACE", "CheckError", "ask", "run"]
