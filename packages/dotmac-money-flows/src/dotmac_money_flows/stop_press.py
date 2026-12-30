"""The presses that say whether an unpaid prepaid service is stopped.
Money-flows asks; the stops link writes its switch and whoever warns says how
many days before. Nothing here stops anything."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.person_now import holders
from dotmac_kernel.point_calls import say_missing
from dotmac_kernel.role_rights import roles_with
from sqlalchemy.orm import Session

#: Contributed by what stops a service for an unpaid charge.
STOP_PRESS_POINT: Final = "money_flows.stop_press"
#: Contributed by what warns a customer before such a stop.
STOP_WARNING_POINT: Final = "money_flows.stop_warning"
#: The only command that writes the stop switch.
STOPS_COMMAND: Final = "money_flows.charging.stops"


#: the answer a press is saving, for who is asked while it does
_ANSWER: Final = "money_flows.stops.without_warning"


@contextmanager
def answering(db: Session, without_warning: bool) -> Iterator[None]:
    """Around a press: whoever asks meanwhile hears the answer being given."""
    db.info[_ANSWER] = without_warning
    try:
        yield
    finally:
        db.info.pop(_ANSWER, None)


def being_answered(db: Session) -> bool | None:
    """Without warning, as the press being saved says it; None: no press."""
    return db.info.get(_ANSWER)


class StopPress(Protocol):
    def waiting(self, db: Session, tenant_id: UUID) -> int:
        """Services that wait unpaid and are not stopped."""
        ...

    def numbers(self, db: Session, tenant_id: UUID) -> Iterable[tuple[str, str]]:
        """Every number of days the press shows: what, and how many."""
        ...

    def choose(
        self, db: Session, tenant_id: UUID, stop: bool, person: UUID, why: str
    ) -> None: ...


class StopWarning(Protocol):
    def services(self, db: Session, tenant_id: UUID) -> int:
        """Prepaid services a stop would reach."""
        ...

    def numbers(self, db: Session, tenant_id: UUID) -> Iterable[tuple[str, str]]:
        """Every number of days the press shows: what, and how many."""
        ...


def _ports(point: str) -> list[Any]:
    say_missing(point)
    return [found.target for found in active_contributions(point)]  # type: ignore[attr-defined]


def choose_stops(db: Session, tenant_id: UUID, *, stop: bool, why: str) -> None:
    """A person's answer to "Stop prepaid services that aren't paid"."""
    person = signed_in_person(db)
    if person is None:
        raise ConflictError("A person decides about prepaid stops.", code="blocked")
    stoppers: list[StopPress] = _ports(STOP_PRESS_POINT)
    if stop and not stoppers:
        raise ConflictError("Nothing here stops a service: answer no.", code="blocked")
    for stopper in stoppers:
        stopper.choose(db, tenant_id, stop, person.id, why)


def _who(db: Session, tenant_id: UUID, what: str, right: str) -> str:
    names = ", ".join(roles_with(db, tenant_id, right)) or "no role"
    people = len(holders(db, tenant_id, right))
    return f"Who may switch charging {what}: {names} (people: {people})"


def stop_rows(
    db: Session,
    tenant_id: UUID,
    stop: bool,
    switch_right: str,
    stop_right: str,
    without_warning: bool = False,
) -> list[tuple[str, str]]:
    """What the press shows about stops and about who may press: ``(what,
    how many services)``."""
    stoppers: list[StopPress] = _ports(STOP_PRESS_POINT)
    warnings: list[StopWarning] = _ports(STOP_WARNING_POINT)
    prepaid = sum(port.services(db, tenant_id) for port in warnings)
    waiting = sum(port.waiting(db, tenant_id) for port in stoppers)
    if without_warning:
        said = (
            "are stopped at the end of the paid time, also when the customer "
            "was not told"
        )
    elif stop:
        said = "are stopped when their charge is not paid"
    else:
        said = "go on without being paid"
    rows = [
        (f"Prepaid services that {said}", str(prepaid)),
        ("Services waiting for payment now", str(waiting)),
    ]
    for port in (*warnings, *stoppers):
        rows.extend(
            (f"{what}: {value}", "") for what, value in port.numbers(db, tenant_id)
        )
    rows.append((_who(db, tenant_id, "on", switch_right), ""))
    rows.append((_who(db, tenant_id, "off", stop_right), ""))
    return rows


__all__ = [
    "STOPS_COMMAND",
    "STOP_PRESS_POINT",
    "STOP_WARNING_POINT",
    "StopPress",
    "StopWarning",
    "answering",
    "being_answered",
    "choose_stops",
    "stop_rows",
]
