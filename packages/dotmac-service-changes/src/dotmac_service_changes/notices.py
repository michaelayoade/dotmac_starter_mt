"""Who hears of a change: staff of a proposal and of a visit to be made, the
customer of agreed, refused and done. A planned visit is told by whoever keeps
visits, once.

For an application that also composes the notices module: it gives this module
through ``with_notices``."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any, Final

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.role_rights import roles_with
from dotmac_template_studio import NOTICE_POINT, NoticeType, raise_notice
from sqlalchemy.orm import Session

from dotmac_service_changes import ports
from dotmac_service_changes.definitions import CONFIRM

#: Who plans visits, where the module that keeps them is composed.
_PLANS_VISITS: Final = "work_orders.visit.change"

_SAID: Final = {
    "proposal": (
        "staff",
        "A move is waiting for you",
        "{service}: a customer asked to move. Complete the request.",
    ),
    "decide": (
        "staff",
        "A plan change is waiting for your decision",
        "{service}: a customer asked for a change the rules don't allow by itself.",
    ),
    "allowed": (
        "customer",
        "Your request is allowed",
        "{service}: {detail}",
    ),
    "visit_needed": (
        "staff",
        "A visit is needed for a move",
        "{service}: the move is agreed. Make the visit from the request.",
    ),
    "agreed": ("customer", "Your change is agreed", "{service}: {detail}"),
    "refused": (
        "customer",
        "Your change will not be made",
        "{service}: {detail}",
    ),
    "done": ("customer", "Your change is done", "{service}: the change is made."),
}
NOTICES: Final = {
    what: NoticeType(
        code=f"service_changes.{what}",
        label=subject,
        variables=("service", "detail"),
        audiences=(audience,),
        outside=(audience,) if audience == "customer" else (),
        channels=("email",),
        sample={"service": "Service", "detail": "Detail"},
    )
    for what, (audience, subject, _) in _SAID.items()
}
TEXTS: Final = tuple(
    MessageText(f"service_changes.{what}", subject, body)
    for what, (_, subject, body) in _SAID.items()
)


def _tell(db: Session, row: Any, what: str, when: datetime | None) -> None:
    notice = NOTICES[what]
    detail = {
        "agreed": row.price_said,
        "refused": row.stands or row.rationale,
    }.get(what) or ""
    values = {"service": row.label or "Service", "detail": detail}
    key = f"{notice.code}:{row.id}" + ("" if when is None else f":{when:%Y%m%d%H%M}")
    about = ("service", row.service_id) if row.service_id else None
    if _SAID[what][0] == "staff":
        # nobody, where no module here plans visits
        roles = roles_with(
            db,
            row.tenant_id,
            CONFIRM if what in ("proposal", "decide") else _PLANS_VISITS,
        )
        if roles:
            raise_notice(
                db,
                row.tenant_id,
                notice,
                key=key,
                values=values,
                roles=roles,
                about=about,
            )
        return
    services = ports.services_side()
    if services is None or row.customer_id is None:
        return
    parties = services.people(db, row.tenant_id, row.customer_id)
    if parties:
        raise_notice(
            db,
            row.tenant_id,
            notice,
            key=key,
            values=values,
            audiences={"customer": parties},
            about=about,
        )


def with_notices(module: Any) -> Any:
    ports.bind_tell(_tell)
    return replace(
        module,
        tenant_dependencies=(*module.tenant_dependencies, "template_studio"),
        contributions=(
            *module.contributions,
            *(Contribution(NOTICE_POINT, one) for one in NOTICES.values()),
            *(Contribution(MESSAGE_TEXTS_POINT, one) for one in TEXTS),
        ),
    )


__all__ = ["NOTICES", "with_notices"]
