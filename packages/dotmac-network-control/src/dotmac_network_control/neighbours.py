"""What a router itself sees next to it, for whoever keeps links. A read, off
until switched on; nothing is written to any device."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import select

from dotmac_network_control import kinds, settings
from dotmac_network_control.models import Custody, DeviceAccess


class Neighbours:
    def __init__(self, carrier: Callable[[], Any]) -> None:
        #: ``() -> Carrier | None``, as installed by the application.
        self._carrier = carrier

    def neighbours(
        self, sessions: Any, tenant_id: UUID
    ) -> list[tuple[str, list[tuple[str, str, str]]]]:
        carrier = self._carrier()
        with sessions.transaction() as db:
            spec = settings.READ_NEIGHBOURS
            if carrier is None or not resolve_value(
                db, spec.domain, spec.key, tenant_id=tenant_id
            ):
                return []
            held = [
                (row.device_ref, row.device_type, row.connection, row.address)
                for row in db.scalars(
                    select(DeviceAccess).where(
                        DeviceAccess.tenant_id == tenant_id,
                        DeviceAccess.custody == Custody.OK,
                    )
                )
            ]
        at = {address: ref for ref, _, _, address in held if address}
        named = {ref.casefold(): ref for ref, _, _, _ in held}
        found = []
        for ref, device_type, connection, address in held:
            if not kinds.of(device_type).router:
                continue
            base = {"device_address": address} if address else {}
            try:
                answer = carrier.read(
                    sessions.transaction,
                    tenant_id,
                    connection,
                    "router.neighbor.list.v1",
                    base,
                )
            except LookupError:
                continue  # it keeps what it last said
            found.append(
                (ref, [_row(row, at, named) for row in answer.get("neighbors") or ()])
            )
        return found


def _row(
    row: Mapping[str, object], at: Mapping[str, str], named: Mapping[str, str]
) -> tuple[str, str, str]:
    """``(other, port here, port there)``: the other device by its reference
    where its address or name is known here, else as the router words it."""
    identity = str(row.get("identity") or "").strip()
    other = (
        at.get(str(row.get("address") or ""))
        or named.get(identity.casefold())
        or identity
        or str(row.get("mac-address") or "")
    )
    return (
        other,
        str(row.get("interface") or ""),
        str(row.get("interface-name") or ""),
    )
