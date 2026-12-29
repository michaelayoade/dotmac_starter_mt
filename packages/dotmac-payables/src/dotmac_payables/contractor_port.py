"""What the visit flows ask of the integrator, given by ``contractor_feed``
where the two are composed. Nothing else in payables knows it.

Without it nothing is received and nothing is matched: a line that was received
while it stood is then held as after a restore.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

#: The restore mark where nothing can read one. No restore mark looks like it.
NO_LINK_MARK: Final = "no link"


@dataclass(frozen=True, slots=True)
class Integrator:
    #: ``(db, tenant_id, application)`` -> the ids of every connection that
    #: reads from that application, replaced ones too.
    reading_from: Callable[[Any, UUID, str], list[UUID]]
    #: ``(db, tenant_id, connections, kind, other_id)`` -> the own ids that
    #: record of theirs is matched to now.
    matched_to: Callable[[Any, UUID, list[UUID], str, str], set[str]]
    #: ``(db, tenant_id, connections, kind)`` -> whether any record of that
    #: kind is matched now.
    any_matched: Callable[[Any, UUID, list[UUID], str], bool]
    #: ``(db, tenant_id)`` -> ``(mark, a restore is not confirmed yet)``.
    restore_state: Callable[[Any, UUID], tuple[str, bool]]
    #: ``(db, tenant_id, application)`` -> the sender's restore mark, or None.
    source_mark: Callable[[Any, UUID, str], Any]


_INTEGRATOR: list[Integrator] = []


def install_integrator(integrator: Integrator) -> None:
    _INTEGRATOR[:] = [integrator]


def integrator() -> Integrator | None:
    return _INTEGRATOR[0] if _INTEGRATOR else None


__all__ = ["NO_LINK_MARK", "Integrator", "install_integrator", "integrator"]
