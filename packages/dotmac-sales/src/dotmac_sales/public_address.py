"""The address on a public form: a place from the list, the street, a point
where the visitor allows it, and what they are told about being served.

The enquiry keeps what this submission said and what coverage answered, as it
came; the lead takes it where it has no address yet. What a stranger reads is made from
the enquiry alone, so it says nothing about anybody already known."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal, InvalidOperation
from uuid import UUID

from dotmac_forms import (
    FieldType,
    Question,
    Section,
    Told,
)
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy.orm import Session

from dotmac_sales import coverage
from dotmac_sales.intake import Address
from dotmac_sales.models import Lead, LeadEnquiry
from dotmac_sales.public_places import (
    ASKED,
    CAN_TELL,
    NOT_YET,
    SERVED,
    WILL_CHECK,
    places,
)
from dotmac_sales.settings import (
    PUBLIC_ANSWERS_A_DAY,
    PUBLIC_ASKS_ADDRESS,
    PUBLIC_COVERAGE_SAID,
)

PLACE = "sales_place"
STREET = "sales_street"

_TITLE = T("sales.public.address", "Your address")
_PLACE = T("sales.public.place", "Area")
_STREET = T("sales.public.street", "Street and house number")
_TELL = T("sales.public.tell", "Tell me when you serve this place")
_WILL_TELL = T("sales.public.will_tell", "We will tell you when we serve this place.")


def asks(db: Session, tenant_id: UUID) -> tuple[Section, ...]:
    if not resolve(db, PUBLIC_ASKS_ADDRESS, tenant_id=tenant_id):
        return ()
    listed = places(db, tenant_id)
    if not listed:
        return ()
    return (
        Section(
            "sales_address",
            _TITLE.default,
            (
                Question(PLACE, _PLACE.default, FieldType.DROPDOWN, options=listed),
                Question(STREET, _STREET.default),
            ),
        ),
    )


def asks_point(db: Session, tenant_id: UUID) -> bool:
    return bool(asks(db, tenant_id))


def _point(answers: Mapping[str, str]) -> tuple[Decimal, Decimal] | None:
    """A point a browser could have given, or none: it is typed by a stranger."""
    try:
        latitude, longitude = (
            Decimal(answers.get(key, "")).quantize(Decimal("0.000001"))
            for key in ("here.latitude", "here.longitude")
        )
        if abs(latitude) <= 90 and abs(longitude) <= 180:
            return latitude, longitude
    except (InvalidOperation, ValueError):
        pass
    return None


def heard(db: Session, tenant_id: UUID, answers: Mapping[str, str]) -> Address | None:
    """The address a submission gave, with coverage asked; None where it gave
    no area from the list."""
    given = answers.get(PLACE, "")
    if not given or given not in {ref for ref, _ in places(db, tenant_id)}:
        return None
    place_id = UUID(given)
    point = _point(answers)
    found = coverage.ask(
        db,
        tenant_id,
        place_id,
        None if point is None else (float(point[0]), float(point[1])),
    )
    latitude, longitude = (None, None) if point is None else point
    return Address(
        place_id,
        " ".join(answers.get(STREET, "").split())[:500] or None,
        latitude,
        longitude,
        coverage.UNKNOWN if found is None else found.reachable,
    )


def _said(db: Session, tenant_id: UUID, enquiry_id: UUID) -> LeadEnquiry | None:
    enquiry = db.get(LeadEnquiry, enquiry_id)
    if enquiry is None or enquiry.tenant_id != tenant_id or not enquiry.place_id:
        return None
    return enquiry


def answers_a_day(db: Session, tenant_id: UUID) -> int:
    return int(resolve(db, PUBLIC_ANSWERS_A_DAY, tenant_id=tenant_id) or 0)


def _tellable(db: Session, tenant_id: UUID, enquiry: LeadEnquiry) -> bool:
    return bool(
        enquiry.email and CAN_TELL and all(can(db, tenant_id) for can in CAN_TELL)
    )


def answered(
    db: Session, tenant_id: UUID, submission_id: UUID, *, may_tell: bool = False
) -> Told | None:
    enquiry = _said(db, tenant_id, submission_id)
    if enquiry is None:
        return None
    if may_tell and resolve(db, PUBLIC_COVERAGE_SAID, tenant_id=tenant_id):
        if enquiry.coverage_answer == coverage.YES:
            return Told(SERVED.default)
        if enquiry.coverage_answer == coverage.NO and _tellable(db, tenant_id, enquiry):
            return Told(NOT_YET.default, _TELL.default)
    return Told(WILL_CHECK.default)


def tell_me(db: Session, tenant_id: UUID, submission_id: UUID) -> Told | None:
    """Their own consent to be told when the place is served, kept with the
    words they pressed. It is no consent to anything else."""
    enquiry = _said(db, tenant_id, submission_id)
    if (
        enquiry is None
        or enquiry.coverage_answer != coverage.NO
        or not _tellable(db, tenant_id, enquiry)
        or not resolve(db, PUBLIC_COVERAGE_SAID, tenant_id=tenant_id)
    ):
        return None
    lead = db.get(Lead, enquiry.lead_id)
    if lead is not None and lead.tell_when_served_at is None:
        lead.tell_when_served_at = datetime.now(enquiry.received_at.tzinfo)
        lead.tell_when_served_words = _TELL.default[:500]
        write_audit_event(
            db,
            tenant_id=tenant_id,
            actor_type="system",
            actor_id="sales.public",
            action="sales.lead.tell_when_served",
            entity_type="lead",
            entity_id=str(lead.id),
        )
        db.flush()
        for send in ASKED:
            send(db, tenant_id, lead)
    return Told(_WILL_TELL.default)
