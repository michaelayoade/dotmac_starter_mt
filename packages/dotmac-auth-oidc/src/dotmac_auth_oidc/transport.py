"""What this package needs from whoever makes the requests.

It opens no connection itself: outside connections go through the integrator,
which gives a `Transport` (its sign-in connector). Every outbound request goes
through it, so the security tests drive real token validation with a fake one.

Redirects must never be followed: a 302 from a discovery or key address means
the document parsed came from a host the operator did not configure. The
protocol cannot enforce that, so the implementation owns it.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

DEFAULT_TIMEOUT_SECONDS = 10.0

# A provider's discovery document and key set are small. A response far larger
# than either is either a misconfigured URL or something trying to exhaust the
# client, and parsing it to find out is the wrong order of operations.
MAX_RESPONSE_BYTES = 512 * 1024


@runtime_checkable
class Transport(Protocol):
    """The minimal HTTP surface this package needs.

    Two methods, both synchronous. A consumer that wants its own pooled client,
    proxy configuration, retry policy or observability supplies an object with
    these methods and never inherits this package's httpx pin.
    """

    def get_json(self, url: str, *, timeout: float) -> dict[str, object]:
        """GET `url`, expect JSON.

        **Must not follow redirects.** A custom implementation is trusted to
        honour this — nothing here can check it, and a transport that follows a
        302 lets the network choose which key set decides identity.
        """
        ...

    def post_form(
        self,
        url: str,
        *,
        data: dict[str, str],
        auth: tuple[str, str] | None,
        timeout: float,
    ) -> dict[str, object]:
        """POST `url` form-encoded, expect JSON. Must not follow redirects."""
        ...


__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "MAX_RESPONSE_BYTES",
    "Transport",
]
