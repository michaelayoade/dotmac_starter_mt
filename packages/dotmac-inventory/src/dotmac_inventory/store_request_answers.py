"""The asking side's "last heard" of its requests: what the asked application
answers. The flow writes only what was heard; a job takes the step it calls for,
so no status is written by a flow."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from sqlalchemy import select

from dotmac_inventory.models import StoreRequest, StoreRequestLine

#: What may be heard; anything else is left out.
STATES: Final = (
    "taken",
    "approved",
    "part_done",
    "done",
    "refused",
    "withdrawn",
    "kept",
)


def take_answer(db: Any, record: Any) -> None:
    """The flow's ``apply``. Only the application a request was sent to is
    heard about it."""
    said = record.payload
    if said.get("deleted"):
        return
    application = str(said.get("source_application") or "")
    sent = said["record"]
    try:
        record_id = UUID(str(sent["request"]))
    except ValueError:
        return
    row = db.scalar(
        select(StoreRequest)
        .where(
            StoreRequest.tenant_id == record.tenant_id,
            StoreRequest.id == record_id,
        )
        .with_for_update()
    )
    if (
        row is None
        or not application
        or row.application != application
        or sent.get("state") not in STATES
    ):
        return
    row.answer_heard_at = datetime.now(UTC)
    row.answer_state = sent["state"]
    row.answer_number = (str(sent.get("number") or "")[:80]) or None
    row.answer_reason = (str(sent.get("reason") or "")[:300]) or None
    day = sent.get("expected_on")
    row.answer_expected_on = date.fromisoformat(day) if day else None
    heard = {str(x["id"]): x for x in sent.get("lines") or ()}
    for line in db.scalars(
        select(StoreRequestLine).where(
            StoreRequestLine.tenant_id == record.tenant_id,
            StoreRequestLine.request == row.id,
        )
    ):
        if (found := heard.get(str(line.id))) is None:
            continue
        line.issued = Decimal(str(found["issued"]))
        line.to_come = Decimal(str(found["to_come"]))
        line.serials = ", ".join(found.get("serials") or ()) or None
    db.flush()


__all__ = ["STATES", "take_answer"]
