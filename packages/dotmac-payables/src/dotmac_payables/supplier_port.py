"""What the supplier flow asks of the integrator, given by ``supplier_feed``
where the two are composed. Nothing else in payables knows it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Integrator:
    #: ``(ctx, installation_id, own_id, other_id)`` -> False where that supplier
    #: there is another one here already.
    link: Callable[[Any, UUID, str, str], bool]
    #: ``(ctx, installation_id, own_id, reason)`` -> "", "not_permitted" or
    #: "no_connection".
    correct: Callable[[Any, UUID, str, str], str]
    #: ``(db, tenant_id, application)`` -> the connections that application
    #: reads from here through (a query of their ids).
    reading_from: Callable[[Any, UUID, str], Any]
    #: ``(db, tenant_id, installation_id)`` -> the application that connection
    #: reads from, or "".
    source_of: Callable[[Any, UUID, UUID], str]


_INTEGRATOR: list[Integrator] = []


def install_integrator(integrator: Integrator) -> None:
    _INTEGRATOR[:] = [integrator]


def integrator() -> Integrator | None:
    return _INTEGRATOR[0] if _INTEGRATOR else None


__all__ = ["Integrator", "install_integrator", "integrator"]
