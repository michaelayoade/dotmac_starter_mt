"""The connections to an address somebody typed.

:func:`~dotmac_integration.spi.typed_address` is only worth something if the
connection goes to the address it returned. These do both, and keep the typed
name for the ``Host`` header and the certificate. Neither reads a proxy: behind
one, the check would say nothing about where the request ends.

``httpx`` and ``urllib3`` belong to the connectors that ask, so they are imported
where they are used.
"""

from __future__ import annotations

from typing import Any

from dotmac_integration.spi import (
    AddressNotFound,
    NetworkTargetError,
    typed_address,
)

__all__ = [
    "REFUSED",
    "AddressRefused",
    "http_transport",
    "pinned_pool",
    "was_refused",
]

#: The code of a typed address that may not be connected to.
REFUSED = "address_refused"
#: What is raised for a name that gave no address; not a refusal.
_NOT_FOUND = "name_not_found"


class AddressRefused(RuntimeError):
    """A connection test's answer: ``code`` says why nothing was sent."""

    code = REFUSED


def was_refused(error: BaseException) -> bool:
    """Whether a refused address is what ``error`` came from, through whatever
    the client libraries wrapped it in."""
    seen: set[int] = set()
    at: BaseException | None = error
    while at is not None and id(at) not in seen:
        if REFUSED in str(at):
            return True
        seen.add(id(at))
        at = at.__cause__ or at.__context__
    return False


def _code(error: NetworkTargetError) -> str:
    return _NOT_FOUND if isinstance(error, AddressNotFound) else REFUSED


def http_transport(*, this_computer: bool = False) -> Any:
    """An ``httpx`` transport. A refused address, and a name that gave none, is
    a ``httpx.ConnectError``: nothing was sent."""
    import httpx

    class TypedTransport(httpx.HTTPTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            url = request.url
            port = url.port or (443 if url.scheme == "https" else 80)
            try:
                address = typed_address(url.host, port, this_computer=this_computer)
            except NetworkTargetError as error:
                raise httpx.ConnectError(_code(error), request=request) from None
            # ``Host`` was written from the name; TLS is told the name here.
            request.extensions = {**request.extensions, "sni_hostname": url.host}
            request.url = url.copy_with(host=address)
            try:
                return super().handle_request(request)
            finally:
                request.url = url

    return TypedTransport()


def pinned_pool(manager: Any) -> Any:
    """The same ``urllib3`` pool manager, every new connection of which goes to
    the checked address, and which follows no redirect."""
    from urllib3.connection import HTTPConnection, HTTPSConnection
    from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
    from urllib3.exceptions import NewConnectionError

    def open_to_checked(connection: Any, opened: Any) -> Any:
        name = connection._dns_host
        try:
            address = typed_address(connection.host, connection.port)
        except NetworkTargetError as error:
            raise NewConnectionError(connection, _code(error)) from None
        connection._dns_host = address
        try:
            return opened()
        finally:
            connection._dns_host = name  # TLS and ``Host`` use the name

    class Plain(HTTPConnection):
        def _new_conn(self) -> Any:
            return open_to_checked(self, super()._new_conn)

    class Secure(HTTPSConnection):
        def _new_conn(self) -> Any:
            return open_to_checked(self, super()._new_conn)

    class PlainPool(HTTPConnectionPool):
        ConnectionCls = Plain

    class SecurePool(HTTPSConnectionPool):
        ConnectionCls = Secure

    manager.pool_classes_by_scheme = {"http": PlainPool, "https": SecurePool}
    unfollowed = manager.urlopen

    def urlopen(method: str, url: str, redirect: bool = True, **given: Any) -> Any:
        # whatever the caller asks: a redirect is another address
        return unfollowed(method, url, redirect=False, **given)

    manager.urlopen = urlopen
    return manager
