"""A send's answer, told to the module whose send it was.

``Partner(event_type, Answers(told))``: ``told(db, delivery, outcome)`` in the
save that records the outcome, for deliveries of that ``event_type``. A module
that repeats its own sends says ``owner_repeats``: every road of the integrator
then refuses to send one again. Messages have their own road
(`messages.record`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final

from dotmac_kernel.contributions import ContributionError, active_contributions

__all__ = ["OUTCOMES_POINT", "OWNERS_TO_REPEAT", "Answers", "owner_repeats", "told"]

OUTCOMES_POINT: Final = "integration.delivery_outcomes"
OWNERS_TO_REPEAT: Final = "It is tried again where it was made, on the record itself"
_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Answers:
    told: Callable[[Any, Any, Any], None]
    owner_repeats: bool = False


def _of(event_type: str) -> list[Answers]:
    try:
        entries = active_contributions(OUTCOMES_POINT)
    except ContributionError:
        return []
    return [
        entry.target  # type: ignore[attr-defined]
        for entry in entries
        if entry.code == event_type  # type: ignore[attr-defined]
    ]


def owner_repeats(event_type: str) -> bool:
    return any(one.owner_repeats for one in _of(event_type))


def told(db: Any, delivery: Any, outcome: Any) -> None:
    for one in _of(delivery.event_type):
        # the owner's fault never takes the integrator's own record with it
        try:
            with db.begin_nested():
                one.told(db, delivery, outcome)
        except Exception:
            _log.exception("delivery %s: its owner could not be told", delivery.id)
