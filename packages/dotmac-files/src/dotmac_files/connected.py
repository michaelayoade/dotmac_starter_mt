"""A storage provider over the bucket chosen on the connections page.

Files opens no connection of its own: the application passes ``client_for``,
which gives the organisation's ``storage.object.v1`` client (the integrator's
``live.live_client``). Which organisation is read from the key, so platform
files are not held here. The file rights stay with files.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import IO, Any, Protocol
from uuid import UUID

from dotmac_kernel.preview_guard import refuse_outside

from dotmac_files.providers import (
    ObjectInfo,
    ObjectMissing,
    ReadableObject,
    StorageConflict,
    StorageUnavailable,
)


def _tenant_of(key: str) -> UUID:
    parts = key.split("/")
    try:
        if parts[0] != "tenants":
            raise ValueError
        return UUID(parts[1])
    except (IndexError, ValueError):
        raise StorageUnavailable("this storage holds organisation files only") from None


@contextmanager
def _translated() -> Iterator[None]:
    try:
        yield
    except FileNotFoundError:
        raise ObjectMissing("no object at that key") from None
    except FileExistsError:
        raise StorageConflict("the key already holds other content") from None
    except (ConnectionError, LookupError):
        raise StorageUnavailable("the storage could not be used") from None


class Places(Protocol):
    """Which connection holds which key."""

    def client(self, tenant_id: UUID, key: str) -> tuple[UUID, Any]:
        """The connection that has the key, else the one chosen now, and its
        client. A connection that is off is not replaced by another."""
        ...

    def keep(self, tenant_id: UUID, key: str, connection_id: UUID) -> None: ...

    def forget(self, tenant_id: UUID, key: str) -> None: ...


class ConnectedStorageProvider:
    """``StorageProvider`` through a connection. ``code`` is what rows keep.

    With ``places``, a key stays with the connection it was written to;
    ``client_for`` then serves listing only."""

    def __init__(
        self,
        client_for: Callable[[UUID], Any],
        *,
        code: str = "s3",
        places: Places | None = None,
    ) -> None:
        self._client_for = client_for
        self._places = places
        self.code = code

    #: Its objects are outside: nothing is deleted there while outside work
    #: waits on this database (D-1558).
    reaches_outside = True

    def _at(self, key: str) -> tuple[UUID | None, Any]:
        tenant_id = _tenant_of(key)
        if self._places is None:
            return None, self._client_for(tenant_id)
        return self._places.client(tenant_id, key)

    def put(
        self,
        key: str,
        content: IO[bytes],
        *,
        content_type: str,
        size_bytes: int,
        checksum_sha256: str,
    ) -> None:
        refuse_outside("file storage")
        with _translated():
            connection_id, client = self._at(key)
            client.put(
                key,
                content,
                content_type=content_type,
                size_bytes=size_bytes,
                checksum_sha256=checksum_sha256,
            )
        if self._places is not None and connection_id is not None:
            self._places.keep(_tenant_of(key), key, connection_id)

    def open(self, key: str) -> ReadableObject:
        with _translated():
            found: ReadableObject = self._at(key)[1].open(key)
            return found

    def exists(self, key: str) -> bool:
        with _translated():
            return bool(self._at(key)[1].exists(key))

    def delete(self, key: str) -> None:
        refuse_outside("file storage")
        with _translated():
            self._at(key)[1].delete(key)
        if self._places is not None:
            self._places.forget(_tenant_of(key), key)

    def list(self, prefix: str) -> Iterator[ObjectInfo]:
        with _translated():
            for key, size, modified in self._client_for(_tenant_of(prefix)).list(
                prefix
            ):
                yield ObjectInfo(key, size, modified)


__all__ = ["ConnectedStorageProvider"]
