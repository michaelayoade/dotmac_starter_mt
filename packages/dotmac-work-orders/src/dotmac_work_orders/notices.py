"""The message that a visit moved, on the messages road (the ``notices`` extra).
Importing this module composes it: use ``module_with_notices`` in the app."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.settings_resolver import SettingSpec, resolve_value
from dotmac_template_studio import (
    NOTICE_POINT,
    NoticeType,
    raise_notice,
)
from sqlalchemy.orm import Session, object_session

from dotmac_work_orders.field import bind_handed
from dotmac_work_orders.manifest import module
from dotmac_work_orders.models import WorkOrder
from dotmac_work_orders.records import (
    bind_answers,
    bind_booked,
    bind_choose,
    bind_given,
    bind_held,
    bind_moved,
    bind_sent_back,
)
from dotmac_work_orders.settings import DISPUTES_TOLD, HELD_TOLD

MOVED: Final = NoticeType(
    code="work_orders.visit_moved",
    contact_mark="tickets_visits",
    label="Visit planned or moved",
    variables=("number", "when", "reason"),
    audiences=("customer", "installer"),
    outside=("customer",),
    else_right="work_orders.visit.change",
    channels=("email",),
    sample={"number": "V-1", "when": "2026-01-05 09:00", "reason": "Rain"},
)

FINISHED: Final = NoticeType(
    code="work_orders.visit_finished",
    contact_mark="tickets_visits",
    label="Visit finished",
    variables=("number",),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    sample={"number": "V-1"},
)
DISPUTED: Final = NoticeType(
    code="work_orders.visit_disputed",
    label="Customer does not agree",
    variables=("number", "reason"),
    audiences=("staff",),
    outside=(),
    else_right="work_orders.visit.change",
    channels=("email",),
    sample={"number": "V-1", "reason": "The link is still down"},
)
WAITS: Final = NoticeType(
    code="work_orders.visit_waits_for_payment",
    label="Visit waits for payment",
    variables=("number", "when"),
    audiences=("staff",),
    outside=(),
    else_right="work_orders.visit.change",
    channels=("email",),
    sample={"number": "V-1", "when": "2026-01-05 09:00"},
)
CHOOSE: Final = NoticeType(
    code="work_orders.visit_choose_time",
    contact_mark="tickets_visits",
    label="Choose a time for a visit",
    variables=("number",),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    sample={"number": "V-1"},
)
BOOKED: Final = NoticeType(
    code="work_orders.visit_booked",
    contact_mark="tickets_visits",
    label="Visit booked",
    variables=("number", "when"),
    audiences=("customer", "installer"),
    outside=("customer",),
    else_right="work_orders.visit.change",
    channels=("email",),
    sample={"number": "V-1", "when": "2026-01-05 09:00"},
)
TAKEN_OVER: Final = NoticeType(
    code="work_orders.visit_handed_over",
    label="Visit handed to somebody else",
    variables=("number",),
    audiences=("installer",),
    outside=(),
    channels=("email",),
    sample={"number": "V-1"},
)
SENT_BACK_TOLD: Final = NoticeType(
    code="work_orders.visit_sent_back",
    label="Visit sent back as not good",
    variables=("number", "reason"),
    audiences=("installer",),
    outside=(),
    else_right="work_orders.visit.change",
    channels=("email",),
    sample={"number": "V-1", "reason": "The cable is loose"},
)
_TEXTS: Final = (
    MessageText(
        SENT_BACK_TOLD.code,
        "Visit {number} is open again",
        "Visit {number} was sent back: {reason}",
    ),
    MessageText(
        BOOKED.code,
        "Visit {number} is booked for {when}",
        "Visit {number} is booked for {when}.",
    ),
    MessageText(
        TAKEN_OVER.code,
        "Visit {number} is no longer yours",
        "Visit {number} was handed to somebody else. You need not go.",
    ),
    MessageText(
        WAITS.code,
        "Visit {number} waits for payment",
        "A payment was taken back. Visit {number} stays and waits for it. "
        "It was planned for: {when}.",
    ),
    MessageText(
        CHOOSE.code,
        "Choose a time for visit {number}",
        "Your order is in. Sign in and choose a time for visit {number}.",
    ),
    MessageText(
        MOVED.code,
        "Visit {number} is now planned for {when}",
        "Visit {number} is now planned for {when}. {reason}",
    ),
    MessageText(
        FINISHED.code,
        "Visit {number} is finished",
        "Visit {number} is finished. Sign in to say whether you agree.",
    ),
    MessageText(
        DISPUTED.code,
        "The customer does not agree with visit {number}",
        "The customer does not agree with visit {number}: {reason}",
    ),
)

module_with_notices = replace(
    module,
    dependencies=(*module.dependencies, "template_studio"),
    contributions=(
        *module.contributions,
        *(
            Contribution(NOTICE_POINT, one)
            for one in (
                MOVED,
                FINISHED,
                DISPUTED,
                CHOOSE,
                BOOKED,
                TAKEN_OVER,
                SENT_BACK_TOLD,
                WAITS,
            )
        ),
        *(Contribution(MESSAGE_TEXTS_POINT, text) for text in _TEXTS),
    ),
)


def _ask(row: WorkOrder) -> None:
    """Nothing is asked where the answer was already typed in."""
    db = object_session(row)
    assert db is not None
    if row.signoff or not row.customer_id:
        return
    raise_notice(
        db,
        row.tenant_id,
        FINISHED,
        key=f"visit:{row.id}:finished",
        values={"number": row.public_id},
        audiences={"customer": [row.customer_id]},
        about=("visit", row.id),
    )


def _ask_time(row: WorkOrder) -> None:
    db = object_session(row)
    assert db is not None
    if not row.customer_id:
        return
    raise_notice(
        db,
        row.tenant_id,
        CHOOSE,
        # asked again (let go, then paid again) is told again
        key=f"visit:{row.id}:choose:{datetime.now(UTC).isoformat()}",
        values={"number": row.public_id},
        audiences={"customer": [row.customer_id]},
        about=("visit", row.id),
    )


def _booked(row: WorkOrder) -> None:
    db = object_session(row)
    assert db is not None
    start = row.scheduled_start
    if start is None:
        return
    when = start  # written by the renderer, in the company's zone and format
    raise_notice(
        db,
        row.tenant_id,
        BOOKED,
        key=f"visit:{row.id}:booked:{start.isoformat()}",
        values={"number": row.public_id, "when": when},
        audiences={
            "customer": [row.customer_id] if row.customer_id else [],
            "installer": [row.installer_id] if row.installer_id else [],
        },
        about=("visit", row.id),
    )


def _handed(row: WorkOrder, former: UUID) -> None:
    db = object_session(row)
    assert db is not None
    raise_notice(
        db,
        row.tenant_id,
        TAKEN_OVER,
        key=f"visit:{row.id}:handed:{former}:{datetime.now(UTC).isoformat()}",
        values={"number": row.public_id},
        audiences={"installer": [former]},
        about=("visit", row.id),
    )


def _told(
    db: Session, tenant_id: UUID, spec: SettingSpec[str] = DISPUTES_TOLD
) -> tuple[str, ...]:
    said = resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id)
    return tuple(word.strip() for word in str(said or "").split(",") if word.strip())


def _waits(row: WorkOrder, planned: datetime | None) -> None:
    db = object_session(row)
    assert db is not None
    # the moment itself: written by the renderer, in the company's zone and format
    when: datetime | str = "no time yet" if planned is None else planned
    raise_notice(
        db,
        row.tenant_id,
        WAITS,
        # each time a payment goes back is told once
        key=f"visit:{row.id}:waits:{datetime.now(UTC).isoformat()}",
        values={"number": row.public_id, "when": when},
        roles=_told(db, row.tenant_id, HELD_TOLD),
        about=("visit", row.id),
    )


def _disagreed(row: WorkOrder) -> None:
    db = object_session(row)
    assert db is not None
    raise_notice(
        db,
        row.tenant_id,
        DISPUTED,
        key=f"visit:{row.id}:disputed",
        values={"number": row.public_id, "reason": row.signoff_reason or ""},
        roles=_told(db, row.tenant_id),
        about=("visit", row.id),
    )


def _given(row: WorkOrder) -> None:
    """A technician given to a planned visit: only they need to hear of it."""
    if row.scheduled_start is not None:
        _tell(row, row.scheduled_start, "", customer=False)


def _tell(
    row: WorkOrder, start: datetime, reason: str, *, customer: bool = True
) -> None:
    db = object_session(row)
    assert db is not None
    when = start  # written by the renderer, in the company's zone and format
    raise_notice(
        db,
        row.tenant_id,
        MOVED,
        key=f"visit:{row.id}:moved:{start.isoformat()}:{datetime.now(UTC).isoformat()}",
        values={"number": row.public_id, "when": when, "reason": reason},
        audiences={
            "customer": [row.customer_id] if customer and row.customer_id else [],
            "installer": [row.installer_id] if row.installer_id else [],
        },
        about=("visit", row.id),
    )


def _returned(row: WorkOrder, reason: str) -> None:
    """Back to the installer who did it; the customer hears nothing."""
    db = object_session(row)
    assert db is not None
    if not row.installer_id:
        return
    raise_notice(
        db,
        row.tenant_id,
        SENT_BACK_TOLD,
        key=f"visit:{row.id}:sent_back:{datetime.now(UTC).isoformat()}",
        values={"number": row.public_id, "reason": reason},
        audiences={"installer": [row.installer_id]},
        about=("visit", row.id),
    )


bind_sent_back(_returned)
bind_moved(_tell)
bind_given(_given)
bind_held(_waits)
bind_booked(_booked)
bind_handed(_handed)
bind_choose(_ask_time)
bind_answers(_ask, _disagreed)

__all__ = ["MOVED", "module_with_notices"]
