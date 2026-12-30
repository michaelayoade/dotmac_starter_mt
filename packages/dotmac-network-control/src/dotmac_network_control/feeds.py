"""What a router's default route says about what feeds it: the managed device
that holds the gateway's address."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

from sqlalchemy import select

from dotmac_network_control import kinds
from dotmac_network_control.models import Custody, DeviceAccess


class DefaultRoutes:
    def __init__(self, carrier: Callable[[], Any]) -> None:
        #: ``() -> Carrier | None``, as installed by the application.
        self._carrier = carrier

    def proposals(self, sessions: Any, tenant_id: UUID) -> list[tuple[str, str, str]]:
        carrier = self._carrier()
        if carrier is None:
            return []
        with sessions.transaction() as db:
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
                    "router.row.read.v1",
                    {**base, "resource": "ipv4_route"},
                )
            except LookupError:
                continue
            for row in answer.get("rows") or ():
                fields = row.get("fields") or {}
                if fields.get("dst-address") != "0.0.0.0/0":
                    continue
                if str(fields.get("disabled", "")) == "true":
                    continue
                gateway = str(fields.get("gateway", "")).split("%")[0]
                upper = at.get(gateway)
                if upper is not None and upper != ref:
                    found.append((upper, ref, "forwarding"))
        return found
