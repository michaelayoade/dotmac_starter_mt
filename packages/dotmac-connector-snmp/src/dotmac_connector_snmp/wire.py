"""The two questions SNMP is asked. Nothing here can write: the library's
setting command is not imported."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol


class SnmpError(RuntimeError):
    """``code`` only: a device's words could hold what was sent to it."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class Device:
    address: str
    port: int
    timeout: float
    retries: int
    #: v2c; empty where ``user`` is given.
    community: str = field(default="", repr=False)
    user: str = ""
    auth_password: str = field(default="", repr=False)
    priv_password: str = field(default="", repr=False)


class Session(Protocol):
    def get(self, device: Device, oids: Sequence[str]) -> Mapping[str, Any]:
        """``oid -> value``; an oid the device doesn't know is left out."""
        ...

    def table(self, device: Device, column: str) -> Mapping[int, Any]:
        """``row number -> value`` of one column."""
        ...


class PysnmpSession:
    """The library is loaded when a device is first asked."""

    def get(self, device: Device, oids: Sequence[str]) -> Mapping[str, Any]:
        return _run(self._get(device, oids))

    def table(self, device: Device, column: str) -> Mapping[int, Any]:
        return _run(self._table(device, column))

    async def _ready(self, api: Any, device: Device) -> tuple[Any, Any]:
        if device.user:
            keys: dict[str, Any] = {}
            if device.auth_password:
                keys["authKey"] = device.auth_password
                keys["authProtocol"] = api.usmHMAC192SHA256AuthProtocol
            if device.priv_password:
                keys["privKey"] = device.priv_password
                keys["privProtocol"] = api.usmAesCfb128Protocol
            auth = api.UsmUserData(device.user, **keys)
        else:
            auth = api.CommunityData(device.community, mpModel=1)
        target = await api.UdpTransportTarget.create(
            (device.address, device.port),
            timeout=device.timeout,
            retries=device.retries,
        )
        return auth, target

    async def _get(self, device: Device, oids: Sequence[str]) -> dict[str, Any]:
        api = _library()
        engine = api.SnmpEngine()
        try:
            auth, target = await self._ready(api, device)
            problem, status, _, found = await api.get_cmd(
                engine,
                auth,
                target,
                api.ContextData(),
                *[api.ObjectType(api.ObjectIdentity(oid)) for oid in oids],
                lookupMib=False,
            )
            if problem:
                raise SnmpError(_problem(problem))
            if status:
                raise SnmpError("refused")
            return {
                str(name): value
                for name, value in found
                if not type(value).__name__.startswith("NoSuch")
            }
        finally:
            engine.close_dispatcher()

    async def _table(self, device: Device, column: str) -> dict[int, Any]:
        api = _library()
        engine = api.SnmpEngine()
        rows: dict[int, Any] = {}
        try:
            auth, target = await self._ready(api, device)
            async for problem, status, _, found in api.bulk_walk_cmd(
                engine,
                auth,
                target,
                api.ContextData(),
                0,
                25,
                api.ObjectType(api.ObjectIdentity(column)),
                lexicographicMode=False,
                lookupMib=False,
            ):
                if problem:
                    raise SnmpError(_problem(problem))
                if status:
                    raise SnmpError("refused")
                for name, value in found:
                    rows[int(str(name).rsplit(".", 1)[1])] = value
                if len(rows) > 4096:
                    raise SnmpError("reply_too_large")
            return rows
        finally:
            engine.close_dispatcher()


def _problem(indication: object) -> str:
    """Only silence is "not reached". The device answering that it doesn't take
    the login (a wrong v3 password or user) is something else. (A wrong v2c
    community gets no answer at all, and can't be told from silence.)"""
    if type(indication).__name__ == "RequestTimedOut":
        return "not_reached"
    return "refused"


def _run(asking: Any) -> Any:
    try:
        return asyncio.run(asking)
    except SnmpError:
        raise
    except Exception:  # the library's words may hold what was sent
        raise SnmpError("library_failed") from None


def _library() -> Any:
    try:
        from pysnmp.hlapi.v3arch import asyncio as api
    except ImportError:
        raise SnmpError("library_missing") from None
    return api
