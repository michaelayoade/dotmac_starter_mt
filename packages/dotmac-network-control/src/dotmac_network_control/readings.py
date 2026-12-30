"""Light readings of a router, for whatever keeps them: whether it answers, its
load, and the traffic of named interfaces. A customer router behind an ACS is up
while it goes on reporting there."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import func, select

from dotmac_network_control import kinds, settings
from dotmac_network_control.models import Custody, DeviceAccess

#: Only these mean the device didn't answer. Anything else (a refused password
#: or address, a busy device, a connector that can't work) says nothing about
#: the device: no reading is kept, and the connection shows why.
NOT_REACHED = frozenset({"provider_unavailable", "timeout"})


def _unreached(failed: LookupError) -> dict[str, tuple[int, str]] | None:
    return {"reachable": (0, "yes_no")} if str(failed) in NOT_REACHED else None


def _reported(
    said: Any, *, now: datetime, silent: timedelta
) -> dict[str, tuple[int, str]] | None:
    """By when it last reported; a server that says nothing of it says nothing."""
    try:
        last = datetime.fromisoformat(str(said["devices"][0]["last_inform"]))
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    last = last if last.tzinfo else last.replace(tzinfo=UTC)
    return {"reachable": (int(now - last <= silent), "yes_no")}


class Readings:
    def __init__(self, carrier: Any) -> None:
        #: ``() -> Carrier | None``, as installed by the application.
        self._carrier = carrier

    def read(
        self,
        open_session: Any,
        tenant_id: UUID,
        device_ref: str,
        interfaces: Sequence[str],
    ) -> dict[str, tuple[int, str]] | None:
        carrier = self._carrier()
        with open_session() as db:
            access = db.scalar(
                select(DeviceAccess).where(
                    DeviceAccess.tenant_id == tenant_id,
                    func.upper(DeviceAccess.device_ref) == device_ref.upper(),
                    DeviceAccess.device_type.in_(kinds.codes("read")),
                    DeviceAccess.custody == Custody.OK,
                )
            )
            if carrier is None or access is None:
                return None
            connection, address = access.connection, access.address
            kind, remote = access.device_type, access.remote_ref
            spec = settings.ACS_SILENT_MINUTES
            minutes = (
                int(
                    resolve_value(
                        db, settings.NETWORK_DOMAIN, spec.key, tenant_id=tenant_id
                    )
                )
                if kinds.of(kind).home
                else 0
            )
        base = {"device_address": address} if address else {}

        def ask(capability: str, **more: object) -> Any:
            return carrier.read(
                open_session, tenant_id, connection, capability, {**base, **more}
            )

        if kinds.of(kind).home:
            try:
                said = ask("acs.device.find.v1", device=remote)
            except LookupError:
                return None  # the server's silence is not the router's
            silent = timedelta(minutes=minutes)
            return _reported(said, now=datetime.now(UTC), silent=silent)

        if kinds.of(kind).olt:
            # the lightest thing an OLT answers: whether it answers at all
            try:
                ask("olt.ont.discovered.v1")
            except LookupError as failed:
                return _unreached(failed)
            return {"reachable": (1, "yes_no")}

        if not kinds.of(kind).router:
            try:
                said = ask("device.snmp.read.v1", interfaces=list(interfaces))
            except LookupError as failed:
                return _unreached(failed)
            seen: dict[str, tuple[int, str]] = {"reachable": (1, "yes_no")}
            for row in said.get("interfaces") or ():
                # counts since the device started; the collector makes rates
                for metric in ("in_octets", "out_octets"):
                    if str(row.get(metric)).isdigit():
                        name = f"{metric}:{row['name']}"
                        seen[name] = (int(row[metric]), "octets_total")
            return seen

        try:
            system = ask("router.system.read.v1")
        except LookupError as failed:
            return _unreached(failed)
        found: dict[str, tuple[int, str]] = {"reachable": (1, "yes_no")}
        load = (system.get("resource") or {}).get("cpu-load")
        if str(load).isdigit():
            found["cpu_percent"] = (int(load), "percent")
        for name in interfaces:
            try:
                rate = ask("router.interface.rate.v1", interface=name).get("rate") or {}
            except LookupError:
                continue
            for key, metric in (
                ("rx-bits-per-second", "in_bps"),
                ("tx-bits-per-second", "out_bps"),
            ):
                if str(rate.get(key)).isdigit():
                    found[f"{metric}:{name}"] = (int(rate[key]), "bits_per_second")
        return found
