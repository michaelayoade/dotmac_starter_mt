"""How many sessions one device has at once, across every worker.

A connection to a device is one installation. A connector says its limits in
``device_sessions``: ``{"change": 1, "read": 1}``. A slot is a PostgreSQL
advisory lock on its own connection, so it is freed when the worker dies.
Without the database there is no lock and no session.

``lock_store`` is also the store ``dotmac-device-cli``'s limiter takes.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import sqlalchemy as sa


class DeviceBusy(RuntimeError):
    """Every session of this device is in use."""


class _AdvisoryLocks:
    def __init__(self) -> None:
        from dotmac_kernel.session_runtime import resolve_database_runtime

        engine = resolve_database_runtime().engine
        self._connection = engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        )

    def _call(self, function: str, key: int) -> bool:
        return bool(
            self._connection.execute(
                sa.select(getattr(sa.func, function)(key))
            ).scalar()
        )

    def try_lock(self, key: int) -> bool:
        return self._call("pg_try_advisory_lock", key)

    def unlock(self, key: int) -> None:
        self._call("pg_advisory_unlock", key)

    def try_lock_shared(self, key: int) -> bool:
        return self._call("pg_try_advisory_lock_shared", key)

    def unlock_shared(self, key: int) -> None:
        self._call("pg_advisory_unlock_shared", key)

    def close(self) -> None:
        try:
            self._connection.execute(sa.select(sa.func.pg_advisory_unlock_all()))
        finally:
            self._connection.close()


def lock_store() -> Any:
    return _AdvisoryLocks()


def _key(installation_id: UUID, kind: str, slot: int) -> int:
    label = f"integration.device:{kind}:{installation_id}:{slot}".encode()
    digest = hashlib.blake2b(label, digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


@contextmanager
def session_slot(plugin: Any, installation_id: UUID, kind: str) -> Iterator[None]:
    """Hold one of the device's ``kind`` sessions around a provider call.
    Nothing for a connector that states no limit."""
    limit = getattr(plugin, "device_sessions", {}).get(kind)
    if limit is None:
        yield
        return
    store = lock_store()
    try:
        if not any(
            store.try_lock(_key(installation_id, kind, slot)) for slot in range(limit)
        ):
            raise DeviceBusy(kind)
        yield
    finally:
        store.close()


__all__ = ["DeviceBusy", "lock_store", "session_slot"]
