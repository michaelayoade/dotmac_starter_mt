"""Letting a vendor's person into the supplier portal, and what ends or holds
their place: the contact that ends. A merge of a running vendor's person is
refused by what the model says of its columns (models.py, D-752)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import portal_auth
from dotmac_kernel.address_confirmation import AddressRefused
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import acting
from dotmac_kernel.identity import normalize_email
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, app_address
from dotmac_kernel.portal_web import PREFIXES
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.web_surfaces import INSTALLER
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import (
    VENDOR_SIGN_IN,
    ContactEnded,
    ask_sign_in_address,
    take_back_sign_in_question,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_procurement.contracts import VendorPersonStatus
from dotmac_procurement.models import VendorPerson
from dotmac_procurement.portal_let_in import ticked

__all__ = ["CONTACT_ENDED", "INVITE", "TAKE_BACK"]

#: saying who belongs to a vendor, and giving that person a sign-in
_RIGHTS: Final = (
    "procurement.vendor_person.change",
    "procurement.vendor_person.sign_in",
)
_GONE: Final = T("procurement.let_in.gone", "This vendor's person is not here")
_NOT_IN: Final = T(
    "procurement.let_in.not_let_in",
    "Tick that they see it in the portal first; the person and the vendor must be "
    "switched on",
)
_MOVED: Final = T(
    "procurement.let_in.other_address",
    "They already sign in with another address: change it on Portal sign-ins",
)
#: says nothing of who else has the address
_NOT_THIS: Final = T(
    "procurement.let_in.not_this",
    "This address can't be used: give one recorded on their contact details",
)
_NOTHING_WAITS: Final = T(
    "procurement.take_back.nothing", "No question waits for this person"
)
_NOT_ASKED: Final = T(
    "procurement.let_in.not_asked",
    "The question could not be sent. Record the address on their contact details "
    "and set this app's address first",
)


def _row(ctx: ListContext, record_id: UUID) -> VendorPerson:
    row = ctx.db.get(VendorPerson, record_id)
    if ctx.audience != "staff" or row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_GONE)
    return row


def _said(ctx: ListContext, row: VendorPerson, action: str) -> None:
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_party_id=ctx.actor.id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action=action,
        entity_type="vendor_person",
        entity_id=str(row.id),
        occurred_at=ctx.now,
        details={"person": str(row.person_id)},
    )


def _invite(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _row(ctx, record_id)
    # the contractor's door decides, for this vendor; no second rule beside it
    person = ctx.db.get(Party, row.person_id)
    if (
        person is None
        or not person.is_active
        or row.supplier_id not in set(ctx.db.scalars(ticked(row.person_id)))
    ):
        raise ActionRefused(_NOT_IN)
    address = normalize_email(str(values.get("email") or ""))
    if not address:
        raise ActionRefused(_NOT_THIS)
    kept = portal_auth.signs_in_with(ctx.db, ctx.tenant_id, INSTALLER, row.person_id)
    if kept and kept != address:
        raise ActionRefused(_MOVED)
    base = app_address(ctx.db, ctx.tenant_id)
    if not base:
        raise ActionRefused(ADDRESS_NOT_SET)
    try:
        portal_auth.invite(
            ctx.db,
            tenant_id=ctx.tenant_id,
            audience=INSTALLER,
            party_id=row.person_id,
            address=address,
            sign_in_url=f"{base}{PREFIXES[INSTALLER]}/login",
        )
    except portal_auth.InviteRefused as refused:
        if refused.code not in ("unconfirmed", "not_theirs"):
            raise ActionRefused(
                _NOT_IN
                if refused.code == "person_off"
                else _MOVED
                if refused.code == "other_address"
                else _NOT_THIS
            ) from None
        # the address's owner is asked first: no sign-in until they say yes
        try:
            ask_sign_in_address(
                ctx.db,
                ctx.tenant_id,
                ctx.actor.id,
                INSTALLER,
                row.person_id,
                address,
                purpose=VENDOR_SIGN_IN,
            )
        except AddressRefused:
            raise ActionRefused(_NOT_ASKED) from None
        _said(ctx, row, "portal.address_asked")
        return
    _said(ctx, row, "procurement.vendor_person.let_in")


def _take_back(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _row(ctx, record_id)
    if not take_back_sign_in_question(
        ctx.db,
        ctx.tenant_id,
        ctx.actor.id,
        row.person_id,
        INSTALLER,
        purposes=(VENDOR_SIGN_IN,),
    ):
        raise ActionRefused(_NOTHING_WAITS)
    _said(ctx, row, "portal.question_taken_back")


INVITE: Final = record_action(
    "invite_to_portal",
    T("procurement.vendor_person.invite", "Invite to the portal"),
    _RIGHTS,
    _invite,
    ask=(
        ActionField(
            "email",
            T("procurement.vendor_person.sign_in_address", "Sign-in e-mail address"),
            required=True,
        ),
    ),
    confirm=T(
        "procurement.vendor_person.invite.effect",
        "They are sent a link to choose a password, and see their own firm's "
        "records only. An address they have not confirmed is asked first, with a "
        "reference you give them by phone.",
    ),
    refusals=(_GONE, _NOT_IN, _MOVED, _NOT_THIS, _NOT_ASKED, ADDRESS_NOT_SET),
    applies_to=None,
    shows_once=True,
    # giving access asks the presser's own code
    confirm_self=True,
)

TAKE_BACK: Final = record_action(
    "take_back_question",
    T("procurement.vendor_person.take_back", "Take back the question"),
    ("procurement.vendor_person.sign_in",),
    _take_back,
    confirm=T(
        "procurement.vendor_person.take_back.effect",
        "The link sent to confirm their address stops working.",
    ),
    refusals=(_GONE, _NOTHING_WAITS),
)


def _contact_ended(
    db: Session, tenant_id: UUID, company_party_id: UUID, person_party_id: UUID
) -> None:
    """The vendor's contact ended: their place at this vendor ends with it."""
    from dotmac_procurement.manifest import module

    for row in db.scalars(
        select(VendorPerson).where(
            VendorPerson.tenant_id == tenant_id,
            VendorPerson.supplier_id == company_party_id,
            VendorPerson.person_id == person_party_id,
            VendorPerson.status == VendorPersonStatus.ACTIVE,
        )
    ):
        with acting(db, module, VendorPerson, "end", cause="contact_ended"):
            row.status = VendorPersonStatus.ENDED
    db.flush()


CONTACT_ENDED: Final = ContactEnded("procurement.vendor_people", _contact_ended)
