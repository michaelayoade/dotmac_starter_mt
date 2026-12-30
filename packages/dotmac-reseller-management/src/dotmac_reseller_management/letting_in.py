"""Letting a reseller's person in, and shutting them out: who they act for and
their sign-in, together."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import portal_auth
from dotmac_kernel.address_confirmation import AddressRefused
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.identity import normalize_email
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.models import Party, PartyType, PortalAccess
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, app_address
from dotmac_kernel.portal_web import PREFIXES
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.web_surfaces import RESELLER
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import sign_in_address
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_reseller_management import service
from dotmac_reseller_management.contracts import BindMember
from dotmac_reseller_management.models import (
    ResellerAccount,
    ResellerCustomerAccountBinding,
    ResellerMemberBinding,
    ResellerRequest,
)

__all__ = ["LET_IN", "LET_IN_REFUSALS", "TAKE_BACK", "stop_sign_in"]

#: Both are needed: saying who acts for a reseller, and giving that person a
#: sign-in to the reseller portal. Not the management of all users.
_RIGHTS: Final = (
    "reseller_management.member.change",
    "reseller_management.member.sign_in",
)
_GONE: Final = T("reseller_management.let_in.gone", "This reseller is not active")
_PERSON: Final = T("reseller_management.let_in.person", "Choose a person")
_ELSEWHERE: Final = T(
    "reseller_management.let_in.elsewhere",
    "This person already acts for another reseller",
)
_ADDRESS: Final = T(
    "reseller_management.let_in.address",
    "Give an address nobody else signs in with on the reseller portal",
)
_OFF: Final = T("reseller_management.let_in.off", "This person is switched off")
_SHUT: Final = T(
    "reseller_management.let_in.portal_shut",
    "The reseller portal is shut: open it on its settings page first",
)
_KEPT: Final = T(
    "reseller_management.let_in.kept",
    "This person already signs in with another address. Give that one",
)
_UNCONFIRMED: Final = T(
    "reseller_management.let_in.unconfirmed",
    "Give an address this person confirmed",
)
_MOVED: Final = T(
    "reseller_management.let_in.other_address",
    "They already sign in with another address: change it on Portal sign-ins",
)
_NO_LIST: Final = T(
    "reseller_management.let_in.no_list",
    "What this reseller may do could not be given here",
)
_NO_APP_ADDRESS: Final = ADDRESS_NOT_SET
LET_IN_REFUSALS: Final = (
    _GONE,
    _PERSON,
    _ELSEWHERE,
    _ADDRESS,
    _OFF,
    _SHUT,
    _KEPT,
    _UNCONFIRMED,
    _MOVED,
    _NO_APP_ADDRESS,
    _NO_LIST,
)


def _sees(ctx: ListContext, record: Mapping[str, Any]) -> Mapping[str, int]:
    """What the person will find the first time they sign in."""
    account_id = UUID(str(record["id"]))
    bound = ResellerCustomerAccountBinding
    customers = ctx.db.scalar(
        select(func.count())
        .select_from(bound)
        .where(
            bound.tenant_id == ctx.tenant_id,
            bound.account_id == account_id,
            bound.ended_at.is_(None),
        )
    )
    requests = ctx.db.scalar(
        select(func.count())
        .select_from(ResellerRequest)
        .where(
            ResellerRequest.tenant_id == ctx.tenant_id,
            ResellerRequest.account_id == account_id,
        )
    )
    bound_to = int(customers or 0)
    sees = service.may_see_customers(
        ctx.db, scope=TenantScope(ctx.tenant_id), account_id=account_id
    )
    return {
        "customers": bound_to if sees else 0,
        "hidden": 0 if sees else bound_to,
        "requests": int(requests or 0),
    }


def _let_in(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    account = ctx.db.get(ResellerAccount, record_id)
    if (
        ctx.audience != "staff"
        or account is None
        or account.tenant_id != ctx.tenant_id
        or account.status != "active"
    ):
        raise ActionRefused(_GONE)
    person = ctx.db.get(Party, UUID(str(values["person"])))
    if (
        person is None
        or person.tenant_id != ctx.tenant_id
        or person.party_type != PartyType.person
    ):
        raise ActionRefused(_PERSON)
    # where two people were put together, the one kept is bound and invited
    staying = portal_auth.who_stays(ctx.db, ctx.tenant_id, person.id)
    address = normalize_email(str(values.get("email") or ""))
    if not address or ctx.db.scalar(
        select(PortalAccess.id)
        .where(
            PortalAccess.tenant_id == ctx.tenant_id,
            PortalAccess.audience == RESELLER,
            PortalAccess.email == address,
            PortalAccess.party_id != staying,
        )
        .limit(1)
    ):
        raise ActionRefused(_ADDRESS)
    kept = portal_auth.signs_in_with(ctx.db, ctx.tenant_id, RESELLER, staying)
    if kept and kept != address:
        raise ActionRefused(_KEPT)
    base = app_address(ctx.db, ctx.tenant_id)
    if not base:
        raise ActionRefused(_NO_APP_ADDRESS)
    try:
        service.bind_member(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=BindMember(account.id, str(staying), f"staff:{ctx.actor_id}"),
            recorded_at=ctx.now,
        )
    except service.Conflict:
        raise ActionRefused(_ELSEWHERE) from None
    if values.get("everything") and account.current_authority_revision_id is None:
        # only where nothing was said: a list somebody narrowed stays
        if not ctx.can("reseller_management.account.change"):
            raise ActionRefused(_NO_LIST)
        try:
            service.give_everything(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                account_id=account.id,
                evidence_ref=f"staff:{ctx.actor_id} {ctx.now.isoformat()}"[:255],
                recorded_at=ctx.now,
            )
        except (service.Conflict, service.NotFound):
            raise ActionRefused(_NO_LIST) from None
    try:
        portal_auth.invite(
            ctx.db,
            tenant_id=ctx.tenant_id,
            audience=RESELLER,
            party_id=staying,
            address=address,
            sign_in_url=f"{base}{PREFIXES[RESELLER]}/login",
        )
    except portal_auth.InviteRefused as refused:
        if refused.code not in ("unconfirmed", "not_theirs"):
            raise ActionRefused(
                _SHUT
                if refused.code == "portal_shut"
                else _OFF
                if refused.code == "person_off"
                else _ADDRESS
                if refused.code == "somebody_else"
                else _MOVED
                if refused.code == "other_address"
                else _UNCONFIRMED
            ) from None
        # their owner is asked first: no sign-in until they say yes
        try:
            sign_in_address.ask(
                ctx.db,
                ctx.tenant_id,
                ctx.actor.id,
                RESELLER,
                staying,
                refused.address or address,
                purpose=sign_in_address.MEMBER,
            )
        except AddressRefused as not_asked:
            raise ActionRefused(str(not_asked)) from None
        write_audit_event(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_party_id=ctx.actor.id,
            actor_type="user",
            actor_id=ctx.actor_id,
            action="portal.address_asked",
            entity_type="reseller",
            entity_id=str(account.id),
            occurred_at=ctx.now,
            details={"person": str(staying)},
        )
        return
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_party_id=ctx.actor.id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="reseller_management.member.let_in",
        entity_type="reseller",
        entity_id=str(account.id),
        occurred_at=ctx.now,
        details={"person": str(staying)},
    )


def _numbers(db: Session, tenant_id: UUID, party_id: UUID) -> list[str]:
    """The numbers of the resellers this person acts for."""
    return list(
        db.scalars(
            select(ResellerAccount.code)
            .join(
                ResellerMemberBinding,
                (ResellerMemberBinding.tenant_id == ResellerAccount.tenant_id)
                & (ResellerMemberBinding.account_id == ResellerAccount.id),
            )
            .where(
                ResellerAccount.tenant_id == tenant_id,
                ResellerMemberBinding.member_ref == str(party_id),
                ResellerMemberBinding.ended_at.is_(None),
            )
        )
    )


portal_auth.numbered_by(RESELLER, _numbers)


_NOTHING_WAITS: Final = T(
    "reseller_management.take_back.nothing", "No question waits for this person"
)


def _take_back(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    account = ctx.db.get(ResellerAccount, record_id)
    if ctx.audience != "staff" or account is None or account.tenant_id != ctx.tenant_id:
        raise ActionRefused(_GONE)
    staying = portal_auth.who_stays(ctx.db, ctx.tenant_id, UUID(str(values["person"])))
    # a person acts for one reseller at a time: a question is this reseller's
    # only while they act for it
    here = ctx.db.scalar(
        select(ResellerMemberBinding.id).where(
            ResellerMemberBinding.tenant_id == ctx.tenant_id,
            ResellerMemberBinding.account_id == account.id,
            ResellerMemberBinding.member_ref == str(staying),
            ResellerMemberBinding.ended_at.is_(None),
        )
    )
    if here is None or not sign_in_address.take_back_asked(
        ctx.db,
        ctx.tenant_id,
        ctx.actor.id,
        staying,
        RESELLER,
        purposes=(sign_in_address.MEMBER,),
    ):
        raise ActionRefused(_NOTHING_WAITS)
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_party_id=ctx.actor.id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action="portal.question_taken_back",
        entity_type="reseller",
        entity_id=str(account.id),
        occurred_at=ctx.now,
        details={"person": str(staying)},
    )


TAKE_BACK: Final = record_action(
    "take_back_question",
    T("reseller_management.account.take_back", "Take back the question"),
    ("reseller_management.member.sign_in",),
    _take_back,
    ask=(
        ActionField(
            "person",
            T("reseller_management.person", "Person"),
            kind="record",
            record="party",
            required=True,
        ),
    ),
    confirm=T(
        "reseller_management.account.take_back.effect",
        "The link sent to confirm their address stops working.",
    ),
    refusals=(_GONE, _NOTHING_WAITS),
)


def stop_sign_in(ctx: ListContext, member_ref: str) -> None:
    """The reseller portal sign-in of a person who no longer acts for any."""
    access = ctx.db.scalar(
        select(PortalAccess).where(
            PortalAccess.tenant_id == ctx.tenant_id,
            PortalAccess.audience == RESELLER,
            PortalAccess.party_id == UUID(member_ref),
            PortalAccess.is_active.is_(True),
        )
    )
    if access is not None:
        portal_auth.withdraw_access(ctx.db, access)


LET_IN: Final = record_action(
    "let_in",
    T("reseller_management.account.let_in", "Let this person in"),
    _RIGHTS,
    _let_in,
    ask=(
        ActionField(
            "person",
            T("reseller_management.person", "Person"),
            kind="record",
            record="party",
            required=True,
        ),
        ActionField(
            "email",
            T("reseller_management.sign_in_address", "Sign-in e-mail address"),
            required=True,
        ),
        ActionField(
            "everything",
            T(
                "reseller_management.let_in.everything",
                "Everything a reseller may do today, if nothing was said yet",
            ),
            "checkbox",
        ),
    ),
    confirm=T(
        "reseller_management.account.let_in.effect",
        "They are sent a link to choose a password, and see what this reseller may "
        "see. An address they have not confirmed is asked first, with the reseller "
        "number (give it by phone); a withdrawn sign-in is opened again.",
    ),
    counted=T(
        "reseller_management.account.let_in.counted",
        "They are sent a link to choose a password. They will first see "
        "{customers} customers and {requests} requests; {hidden} more customers "
        "only once the reseller may see them.",
    ),
    counts=_sees,
    refusals=LET_IN_REFUSALS,
    shows_once=True,
    # giving access asks the presser's own code
    confirm_self=True,
)
