"""Telling the customers an outage touches: one message a customer, however many
of their services it is, when it starts and when it is over."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Final
from uuid import UUID

from dotmac_kernel.message_texts import MessageText
from dotmac_template_studio import NoticeType, message_reason, raise_notice
from sqlalchemy.orm import Session

from dotmac_network_assurance.models import Incident


def _still_open(db: Session, tenant_id: UUID, key: str) -> str | None:
    incident = db.get(Incident, UUID(key.split(":")[1]))
    if incident is None or incident.tenant_id != tenant_id:
        return "gone"
    return "solved" if incident.resolved_at is not None else None


OUTAGE: Final = NoticeType(
    code="network_assurance.outage",
    label="Outage",
    variables=("summary",),
    audiences=("customer",),
    outside=("customer",),
    sample={"summary": "No service in an area"},
    still_valid=_still_open,
)
SOLVED: Final = NoticeType(
    code="network_assurance.outage_solved",
    label="Outage solved",
    variables=("summary",),
    audiences=("customer",),
    outside=("customer",),
    sample={"summary": "No service in an area"},
)


def tell(
    db: Session,
    *,
    tenant_id: UUID,
    incident: Incident,
    customer_ids: Iterable[UUID],
    people: Callable[[Session, UUID, UUID], Sequence[UUID]],
    solved: bool,
    why: dict[UUID, str] | None = None,
    words: str = "",
) -> set[UUID]:
    """Told once per customer and outage; a repeat makes no second message.
    Answers the customers a message was made for; ``why`` is given the reason
    for each of the others. ``words`` are sent in place of the outage's own."""
    notice = SOLVED if solved else OUTAGE
    said: set[UUID] = set()
    for customer_id in set(customer_ids):
        parties = list(people(db, tenant_id, customer_id))
        if not parties:
            if why is not None:
                why[customer_id] = "nobody_named"
            continue
        made = raise_notice(
            db,
            tenant_id,
            notice,
            key=key_of(incident.id, customer_id, solved=solved),
            values={"summary": words or incident.summary},
            audiences={"customer": parties},
        )
        # no message made is not told. A switched-off message type or no chosen
        # channel is made at a later try; a row kept for no address or an
        # opt-out stays as it is
        if made:
            said.add(customer_id)
        elif why is not None:
            found = message_reason(
                db,
                tenant_id,
                notice.code,
                key_of(incident.id, customer_id, solved=solved),
            )
            # nothing kept: the message type is switched off
            why[customer_id] = found or "switched_off"
    return said


def key_of(incident_id: UUID, customer_id: UUID, *, solved: bool) -> str:
    state = "solved" if solved else "open"
    return f"outage:{incident_id}:{customer_id}:{state}"


TEXTS: Final = (
    MessageText(
        OUTAGE.code,
        "A fault on our network",
        "A fault may be affecting your service: {summary}",
    ),
    MessageText(SOLVED.code, "The fault is solved", "The fault is solved: {summary}"),
)

__all__ = ["TEXTS", "OUTAGE", "SOLVED", "tell"]
