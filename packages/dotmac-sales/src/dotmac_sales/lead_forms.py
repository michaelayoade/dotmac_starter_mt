"""A lead form of an advert platform becomes a lead enquiry.

Leads arrive through the integrator on ``leads.receive.v1``, in one shape for
every platform (starter-ad-to-sale.md, step 3b); no platform is known here. The
flow is off until a person switches it on for a connection. Once per platform
id. Every answer is kept under the form's own field name; which of them is our
name, e-mail, phone, message, street or marketing yes is an administrator's say
(``LeadFieldMatch``). A consent is a yes only when it was given, its text is
there and it was said to be a marketing one; without one whether they agree to
marketing is not known and they get none, though their own question may be
answered. A lead that can't be taken is set
aside at the integrator and can be run again. Answers are private: never in a
log, an event or a refusal (the integrator keeps only the refusal's name).

This file is sales' link with the integrator (docs/guides/connect-two-modules.md):
it loads only where both modules are listed, so sales and its own web form run
without integration.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID, uuid4, uuid5

from dotmac_integration.capability_registry import (
    CapabilityContract,
    CapabilityOwner,
)
from dotmac_integration.flows import (
    CALLBACK_POINT,
    FLOW_POINT,
    CallbackSpec,
    FlowSpec,
)
from dotmac_kernel.audit_record import set_audit_actor
from dotmac_kernel.channels import lead_connections
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.display import company_day
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_party import normalised
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_sales.intake import FormReceived, Origin, capture_enquiry
from dotmac_sales.models import (
    FormSaid,
    LeadEnquiry,
    LeadFieldMatch,
    LeadFormAnswer,
    LeadSource,
    MatchedField,
)

__all__ = [
    "CALLED_IN",
    "CAPABILITY_ID",
    "FLOWS",
    "LeadNotTaken",
    "lead_contract",
    "module",
    "take_lead",
]

CAPABILITY_ID: Final = "leads.receive.v1"
_METHOD: Final = "lead_form"
_MARKETING: Final = {
    MatchedField.MARKETING_EMAIL: "email",
    MatchedField.MARKETING_PHONE: "phone",
    MatchedField.MARKETING_SMS: "sms",
    MatchedField.MARKETING_WHATSAPP: "whatsapp",
}

_SAID: dict[str, Any] = {"type": "string"}
_NAMED: dict[str, Any] = {"type": "string", "minLength": 1}
#: What a connector that reads lead forms emits. A published schema is never
#: edited: a change is a new ``.vN`` id.
LEAD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "platform",
        "lead_id",
        "submitted_at",
        "person",
        "answers",
        "consents",
    ],
    "properties": {
        "platform": _NAMED,
        "lead_id": _NAMED,
        "form_id": _SAID,
        "form_name": _SAID,
        "campaign_id": _SAID,
        "advert_id": _SAID,
        "submitted_at": _NAMED,
        "test": {"type": "boolean"},
        "person": {
            "type": "object",
            "properties": {"name": _SAID, "email": _SAID, "phone": _SAID},
        },
        "answers": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["field", "values"],
                "properties": {
                    "field": _SAID,
                    "label": _SAID,
                    "values": {"type": "array", "items": _SAID},
                },
            },
        },
        "consents": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["key", "given"],
                "properties": {
                    "key": _SAID,
                    "text": _SAID,
                    "given": {"type": "boolean"},
                    "at": _SAID,
                },
            },
        },
    },
}


def lead_contract(application: str) -> CapabilityContract:
    """What an app that takes lead forms declares among its contracts."""
    return CapabilityContract(
        capability_id=CAPABILITY_ID,
        owner=CapabilityOwner(application=application, module="sales"),
        summary="Somebody filled in a lead form of an advert platform",
        observation_schema=LEAD_SCHEMA,
        keep_rejected=True,
    )


class LeadNotTaken(ValueError):
    """Raised, so the lead is set aside and shown. The class name is the reason
    a person sees; no message holds anything the lead said."""


class LeadWithoutId(LeadNotTaken):
    pass


class LeadWithoutTime(LeadNotTaken):
    pass


class LeadWithoutName(LeadNotTaken):
    pass


class LeadWithoutEmailOrPhone(LeadNotTaken):
    pass


def _text(value: object) -> str:
    return " ".join(str(value or "").split())


def _when(value: object) -> datetime | None:
    """A moment that says its zone, or nothing."""
    try:
        found = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


def _matches(db: Session, tenant_id: UUID, form_ref: str) -> dict[str, MatchedField]:
    """By the form's field name; what is said for this form wins."""
    rows = db.scalars(
        select(LeadFieldMatch).where(
            LeadFieldMatch.tenant_id == tenant_id,
            LeadFieldMatch.form_ref.in_(("", form_ref)),
        )
    ).all()
    found: dict[str, MatchedField] = {}
    for row in sorted(rows, key=lambda one: one.form_ref != ""):
        found[row.field_name.strip().casefold()] = MatchedField(row.ours)
    return found


def _usable(channel: str, value: str) -> bool:
    try:
        return bool(value) and bool(normalised(channel, value))
    except ValueError:
        return False


def _source_named(db: Session, tenant_id: UUID, said: str) -> UUID | None:
    """The lead source in use of exactly this name, else none: the answer stays
    among the form's answers either way."""
    if not said:
        return None
    return db.scalar(
        select(LeadSource.id)
        .where(
            LeadSource.tenant_id == tenant_id,
            func.lower(LeadSource.name) == said.lower(),
            or_(
                LeadSource.ends_on.is_(None),
                LeadSource.ends_on > company_day(db, tenant_id, datetime.now(UTC)),
            ),
        )
        .order_by(LeadSource.id)
        .limit(1)
    )


def take_lead(db: Session, record: Any) -> None:
    """The flow's ``apply``: in the save that takes the record in. A lead taken
    before, or a platform's test lead, changes nothing."""
    tenant_id: UUID = record.tenant_id
    lead: Mapping[str, Any] = record.payload
    platform = _text(lead.get("platform"))[:120]
    lead_id = _text(lead.get("lead_id"))[:240]
    if not platform or not lead_id:
        raise LeadWithoutId
    if lead.get("test") is True:
        return  # a platform's test lead is never a lead
    kept = db.scalar(
        select(LeadEnquiry.id).where(
            LeadEnquiry.tenant_id == tenant_id,
            LeadEnquiry.method == _METHOD,
            LeadEnquiry.source_kind == platform,
            LeadEnquiry.source_ref == lead_id,
        )
    )
    if kept is not None:
        return
    received_at = _when(lead.get("submitted_at"))
    if received_at is None:
        raise LeadWithoutTime
    form_ref = _text(lead.get("form_id"))[:120]
    matches = _matches(db, tenant_id, form_ref)

    rows: list[dict[str, Any]] = []
    matched: dict[MatchedField, list[str]] = {}
    for answer in lead.get("answers") or ():
        field_name = _text(answer.get("field"))
        values = [str(value) for value in answer.get("values") or ()]
        said = ", ".join(value for value in values if value.strip())
        ours = matches.get(field_name.casefold())
        if ours is not None and said.strip():
            matched.setdefault(ours, []).append(said.strip())
        rows.append(
            {
                "sort": FormSaid.ANSWER,
                "field_name": field_name,
                "label": _text(answer.get("label")) or field_name,
                "said": said,
            }
        )

    agreed: set[str] = set()
    for consent in lead.get("consents") or ():
        key = _text(consent.get("key"))
        shown = str(consent.get("text") or "").strip()
        at = _when(consent.get("at"))
        given = consent.get("given") is True
        channel = _MARKETING.get(matches.get(key.casefold()))  # type: ignore[arg-type]
        if channel and given and shown and at is not None:
            agreed.add(channel)
        rows.append(
            {
                "sort": FormSaid.CONSENT,
                "field_name": key,
                "label": key,
                "said": shown,
                "given": given,
                "said_at": at,
            }
        )

    person = lead.get("person") or {}

    def one(key: MatchedField) -> str:
        return _text(matched.get(key, [""])[0])

    name = (
        _text(person.get("name"))
        or one(MatchedField.NAME)
        or _text(f"{one(MatchedField.FIRST_NAME)} {one(MatchedField.LAST_NAME)}")
    )[:200]
    reach: dict[str, str] = {}
    for channel, key in (
        ("email", MatchedField.EMAIL),
        ("phone", MatchedField.PHONE),
    ):
        given_value = _text(person.get(channel)) or one(key)
        if _usable(channel, given_value):
            reach[channel] = given_value
        elif given_value:
            # kept and shown, though nobody can be reached at it
            rows.append(
                {
                    "sort": FormSaid.ANSWER,
                    "field_name": f"person.{channel}",
                    "label": f"person.{channel}",
                    "said": given_value,
                }
            )
    if not name:
        raise LeadWithoutName
    if not reach:
        raise LeadWithoutEmailOrPhone

    connection_id: UUID = record.installation_id
    connection_name = next(
        (
            found.name
            for found in lead_connections(db, tenant_id)
            if found.id == connection_id
        ),
        "",
    )
    actor = connection_id
    set_audit_actor(
        db,
        actor_type="system",
        actor_id=str(actor),
        actor_label=connection_name or "Lead form",
        tenant_id=tenant_id,
    )
    enquiry_id = uuid5(tenant_id, f"{_METHOD}:{platform}:{lead_id}")
    street = "; ".join(matched.get(MatchedField.STREET, []))[:500]
    capture_enquiry(
        db,
        tenant_id=tenant_id,
        actor=actor,
        actor_type="system",
        enquiry_id=enquiry_id,
        name=name,
        email=reach.get("email", ""),
        phone=reach.get("phone", ""),
        message="\n".join(matched.get(MatchedField.MESSAGE, [])),
        method=_METHOD,
        source_kind=platform,
        source_ref=lead_id,
        consent_how=f"lead-form:{enquiry_id}" if agreed else "",
        consent_channels=tuple(sorted(agreed)),
        received_at=received_at,
        origin=Origin(advert_ref=_text(lead.get("advert_id"))),
        form=FormReceived(
            form_ref=form_ref,
            form_name=_text(lead.get("form_name")),
            connection_id=connection_id,
            connection_name=connection_name,
            platform_campaign_ref=_text(lead.get("campaign_id")),
        ),
        lead_source=connection_name,
        heard_source_id=_source_named(db, tenant_id, one(MatchedField.HEARD)),
        street=street,
    )
    for position, row in enumerate(rows, start=1):
        db.add(
            LeadFormAnswer(
                id=uuid4(),
                tenant_id=tenant_id,
                enquiry_id=enquiry_id,
                position=position,
                sort=row["sort"],
                field_name=row["field_name"][:200],
                label=row["label"][:500],
                said=row.get("said") or None,
                given=bool(row.get("given")),
                said_at=row.get("said_at"),
            )
        )
    db.flush()


def _flow(key: str, label: str) -> FlowSpec:
    """A platform whose leads are asked for: a list is declared per connector."""
    return FlowSpec(
        code=f"leads_{key}",
        label=LocalizedText(f"sales.flow.leads_{key}", label),
        connector_key=key,
        capability_id=CAPABILITY_ID,
        resource="leads",
        source_application="",
        apply=take_lead,
        record_kinds=(),
    )


FLOWS: Final = (
    _flow("meta_social", "Facebook and Instagram lead forms"),
    _flow("linkedin", "LinkedIn lead forms"),
)
#: A platform that calls in; no provider is named.
CALLED_IN: Final = CallbackSpec(
    code="lead_intake",
    connector_key="",
    capability_id=CAPABILITY_ID,
    apply=take_lead,
)


#: Off until a connection is switched on; taking a lead in sends nothing.
module: Final = ModuleManifest(
    code="sales_lead_forms",
    version="0.1.0a1",
    core=False,
    joins=("sales", "integration"),
    job_package="dotmac_sales",
    effects=("none",),
    contributions=(
        *(Contribution(FLOW_POINT, flow) for flow in FLOWS),
        Contribution(CALLBACK_POINT, CALLED_IN),
    ),
)
