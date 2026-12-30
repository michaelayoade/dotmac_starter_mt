"""What is said when a service is set to end, or stops being set to end: the
customer is told the last day and what happens to our device, staff are told
too. Nothing is sent while the organisation's mail is off.

What happens to the device is the application's to say (``bind_end_device``)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.settings_resolver import resolve_value
from dotmac_template_studio import NoticeType, raise_notice
from sqlalchemy.orm import Session

from dotmac_subscriptions import stop_warnings
from dotmac_subscriptions.settings import END_NOTICE_ROLES

#: ``words(db, tenant_id, subscription_id)``: one sentence about the device.
_DEVICE: list[Callable[[Session, UUID, UUID], str]] = []


def bind_end_device(words: Callable[[Session, UUID, UUID], str]) -> None:
    _DEVICE[:] = [words]


END_PLANNED = NoticeType(
    # a service is to end, also when staff planned it
    may_opt_out=False,
    code="subscriptions.end_planned",
    label="Your service is to end",
    variables=("service", "last_day", "device"),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    sample={"service": "SVC-000001", "last_day": "31 January 2027", "device": ""},
)
END_DROPPED = NoticeType(
    code="subscriptions.end_withdrawn",
    label="Your service carries on",
    variables=("service",),
    audiences=("customer",),
    outside=("customer",),
    channels=("email",),
    sample={"service": "SVC-000001"},
)
END_PLANNED_STAFF = NoticeType(
    code="subscriptions.end_planned_staff",
    label="A service is to end",
    variables=("service", "last_day"),
    audiences=("staff",),
    outside=(),
    channels=("email",),
    sample={"service": "SVC-000001", "last_day": "31 January 2027"},
)
END_DROPPED_STAFF = NoticeType(
    code="subscriptions.end_withdrawn_staff",
    label="A service is no longer to end",
    variables=("service",),
    audiences=("staff",),
    outside=(),
    channels=("email",),
    sample={"service": "SVC-000001"},
)


def end_changed(db: Session, contract: Any, planned: bool) -> None:
    """``planned``: the last day is now ``contract.planned_on``; else the end
    that was set is off."""
    tenant_id = contract.tenant_id
    service = contract.service_number or contract.description or ""
    values: dict[str, Any] = {"service": service}
    customer = dict(values)
    if planned:
        values["last_day"] = contract.planned_on
        said = _DEVICE[0](db, tenant_id, contract.id) if _DEVICE else ""
        customer = {**values, "device": said}
    # each change is its own occurrence: asked, withdrawn and asked again
    stamp = datetime.now(UTC).isoformat()
    people = (
        ()
        if contract.customer_id is None or not stop_warnings._PEOPLE
        else stop_warnings._PEOPLE[0](db, tenant_id, contract.customer_id)
    )
    notice = END_PLANNED if planned else END_DROPPED
    if people:
        raise_notice(
            db,
            tenant_id,
            notice,
            key=f"{notice.code}:{contract.id}:{stamp}",
            values=customer,
            audiences={"customer": list(people)},
        )
    notice = END_PLANNED_STAFF if planned else END_DROPPED_STAFF
    roles = str(
        resolve_value(
            db, END_NOTICE_ROLES.domain, END_NOTICE_ROLES.key, tenant_id=tenant_id
        )
        or ""
    )
    if named := tuple(role.strip() for role in roles.split(",") if role.strip()):
        raise_notice(
            db,
            tenant_id,
            notice,
            key=f"{notice.code}:{contract.id}:{stamp}",
            values=values,
            roles=named,
        )
