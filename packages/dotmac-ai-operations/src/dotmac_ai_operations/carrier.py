"""How a question reaches a provider: only through the integrator. The assembly
hands over whatever carries it; this module opens no connection.

One process runs one assembly, and its carrier is fixed when it starts: a second
assembly with another kind of carrier is refused rather than answered by the
first one's. The carrier holds no session and no tenant: each call brings them.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from typing import Any, Final, Protocol
from uuid import UUID

CAPABILITY: Final = "ai.model.v1"


class Carrier(Protocol):
    def read(
        self,
        open_session: Callable[[], AbstractContextManager[Any]],
        tenant_id: UUID,
        connection: str,
        capability_id: str,
        payload: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """The answer, or `LookupError` with a short code."""
        ...


_CARRIER: list[Carrier] = []


def install_carrier(carrier: Carrier) -> None:
    """Once per process. The same kind again is the same assembly composed again."""
    if _CARRIER and type(_CARRIER[0]) is not type(carrier):
        raise RuntimeError("one assembly per process: its model carrier is installed")
    _CARRIER[:] = [carrier]


def reset_carrier_for_tests() -> None:
    """Test support only: a running app never takes its carrier away."""
    _CARRIER.clear()


def installed_carrier() -> Carrier | None:
    return _CARRIER[0] if _CARRIER else None


__all__ = [
    "CAPABILITY",
    "Carrier",
    "install_carrier",
    "installed_carrier",
    "reset_carrier_for_tests",
]
