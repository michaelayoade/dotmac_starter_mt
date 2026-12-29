"""Staff invite somebody to the customer's portal: the one "Invite to the portal".

Pressed on the customer for their own person, or on a contact. Whoever is not the
customer's own person needs the switch (off at start) and a part of the portal at
this customer; the customer's own person needs neither, and the presser's right to
manage users. For both, the sign-in goes only to an address the person confirmed
themselves: a colleague's "verified" is not enough, and an existing sign-in keeps
its address. Where they have confirmed none, the press sends a link to confirm it
(`dotmac_kernel.access_links`, with a code) and the sign-in is made only when its
owner does. What they see stays what the portal parts give them, and it is taken
back by the steps that stop or withdraw a sign-in.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import portal_auth
from dotmac_kernel.access_links import (
    HeldAddress,
    LinkAct,
    LinkDone,
    LinkError,
    LinkPurpose,
    LinkRefused,
    end_links,
    links_of,
    live_reference,
    make_link,
    take_back,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.delivery_dispatch import create_dispatch
from dotmac_kernel.display import company_day
from dotmac_kernel.identity import normalize_email
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.models import AccessLink, Party, PartyType, PortalAccess
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, app_address
from dotmac_kernel.portal_switch import portal_open
from dotmac_kernel.portal_web import PREFIXES
from dotmac_kernel.record_actions import give_if_shown
from dotmac_kernel.role_rights import holds
from dotmac_kernel.security import hash_token
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import held_address, record_own_confirmation, ways_held
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_customers import commands
from dotmac_customers.models import CustomerAccount, CustomerContact, PortalRole

INVITE_CONTACTS: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("customers"),
    key="portal_invite_contacts",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Staff may invite a customer's contacts to the portal, "
    "from the contact's page",
)
register_specs([INVITE_CONTACTS])

MANAGE_USERS: Final = "access_admin.users.manage"
#: Sends the question that lets a customer's own person sign in.
INVITE_RIGHT: Final = "customers.account.invite"
REOPEN: Final = T(
    "customers.invite.reopen",
    "Their sign-in was withdrawn: whoever may manage users opens it again",
)
SWITCHED_OFF: Final = T("customers.invite.off", "Inviting contacts is switched off")
NOT_FOUND: Final = T("customers.invite.not_found", "Not found")
NO_PART: Final = T(
    "customers.invite.no_part",
    "Give this person a part of the portal at this customer first",
)
OWN_HERE: Final = T(
    "customers.invite.own_here",
    "This is the customer's own person: invite them on the customer",
)
COMPANY: Final = T(
    "customers.invite.company",
    "This customer is a company: invite a contact, on the contact",
)
OTHER_ADDRESS: Final = T(
    "customers.invite.other_address",
    "This person has a sign-in at another address: change it on Portal sign-ins",
)
NOT_CONFIRMED: Final = T(
    "customers.invite.not_confirmed", "Not a confirmed address of this person"
)
NO_ADDRESS: Final = T(
    "customers.invite.no_address", "Record this person's e-mail address first"
)
CAN_SIGN_IN: Final = T("customers.invite.has", "This person can sign in already")
ADDRESS_TAKEN: Final = T(
    "customers.invite.taken", "That address is another person's sign-in"
)
NOT_LET_IN: Final = T("customers.invite.not_let_in", "This person can't be let in")
PORTAL_SHUT: Final = T(
    "customers.invite.portal_shut",
    "The customer portal is shut: open it on its settings page first",
)
NOTHING_WAITS: Final = T(
    "customers.invite.nothing_waits", "No question waits for an answer"
)
REFUSALS: Final = (
    NOTHING_WAITS,
    SWITCHED_OFF,
    NOT_FOUND,
    NO_PART,
    OWN_HERE,
    COMPANY,
    NO_ADDRESS,
    NOT_CONFIRMED,
    OTHER_ADDRESS,
    CAN_SIGN_IN,
    ADDRESS_TAKEN,
    NOT_LET_IN,
    PORTAL_SHUT,
    ADDRESS_NOT_SET,
    REOPEN,
)
_REFUSED_BY_KERNEL: Final = {
    "somebody_else": ADDRESS_TAKEN,
    "portal_shut": PORTAL_SHUT,
    "other_address": OTHER_ADDRESS,
    "unconfirmed": NOT_CONFIRMED,
    "not_theirs": NOT_CONFIRMED,
    "company": COMPANY,
}


def _account(db: Session, tenant_id: UUID, account_id: UUID) -> CustomerAccount:
    account = db.get(CustomerAccount, account_id)
    if account is None or account.tenant_id != tenant_id:
        raise ActionRefused(NOT_FOUND)
    return account


def _contact(
    db: Session, tenant_id: UUID, contact_id: UUID
) -> tuple[CustomerContact, CustomerAccount]:
    contact = db.get(CustomerContact, contact_id)
    if contact is None or contact.tenant_id != tenant_id or not contact.active:
        raise ActionRefused(NOT_FOUND)
    return contact, _account(db, tenant_id, contact.account_id)


def _own(db: Session, tenant_id: UUID, account: CustomerAccount, person: UUID) -> bool:
    """Whether this is the customer's own person, after any putting together."""
    return portal_auth.who_stays(db, tenant_id, person) == portal_auth.who_stays(
        db, tenant_id, account.party_id
    )


def _needs_part(
    db: Session, tenant_id: UUID, account: CustomerAccount, person_id: UUID
) -> None:
    """For anybody but the customer's own person: the switch, and a part of the
    portal at this customer."""
    if resolve(db, INVITE_CONTACTS, tenant_id=tenant_id) is not True:
        raise ActionRefused(SWITCHED_OFF)
    if not db.scalar(
        select(PortalRole.id)
        .where(
            PortalRole.tenant_id == tenant_id,
            PortalRole.account_id == account.id,
            PortalRole.person_party_id == person_id,
            PortalRole.status == "active",
        )
        .limit(1)
    ):
        raise ActionRefused(NO_PART)


def _sign_in_of(db: Session, tenant_id: UUID, person_id: UUID) -> PortalAccess | None:
    """Their customer sign-in, working or withdrawn."""
    return db.scalars(
        select(PortalAccess).where(
            PortalAccess.tenant_id == tenant_id,
            PortalAccess.audience == CUSTOMER,
            PortalAccess.party_id == person_id,
        )
    ).first()


def _not_taken(db: Session, tenant_id: UUID, person_id: UUID, address: str) -> None:
    if db.scalar(
        select(PortalAccess.id)
        .where(
            PortalAccess.tenant_id == tenant_id,
            PortalAccess.audience == CUSTOMER,
            PortalAccess.email == address,
            PortalAccess.party_id != person_id,
        )
        .limit(1)
    ):
        raise ActionRefused(ADDRESS_TAKEN)


def _has_password(db: Session, tenant_id: UUID, person_id: UUID) -> bool:
    mine = portal_auth.access_of_party(
        db, tenant_id=tenant_id, audience=CUSTOMER, party_id=person_id
    )
    return mine is not None and bool(mine.password_hash)


def _let_in(
    db: Session,
    tenant_id: UUID,
    account: CustomerAccount,
    person_id: UUID,
    address: str,
    actor_party_id: UUID,
) -> None:
    """The sign-in and its link, to an address the person confirmed."""
    base = app_address(db, tenant_id)
    if not base:
        raise ActionRefused(ADDRESS_NOT_SET)
    try:
        done = portal_auth.invite(
            db,
            tenant_id=tenant_id,
            audience=CUSTOMER,
            party_id=person_id,
            address=address,
            sign_in_url=f"{base}{PREFIXES[CUSTOMER]}/login",
        )
    except portal_auth.InviteRefused as refused:
        raise ActionRefused(_REFUSED_BY_KERNEL.get(refused.code, NOT_LET_IN)) from None
    commands.audit(
        db,
        TenantScope(tenant_id),
        actor_party_id,
        commands.AUDIT_SIGN_IN,
        account.id,
        {"what": "invited", "parties": [str(done.party_id)]},
    )


def _kept_address(db: Session, tenant_id: UUID, person_id: UUID) -> HeldAddress | None:
    """Where a confirmation goes: the address they sign in with, where they have a
    sign-in, else their main one as staff keep it. An address only claimed for
    them gets nothing."""
    access = _sign_in_of(db, tenant_id, person_id)
    found = held_address(
        db, tenant_id, person_id, "email", None if access is None else access.email
    )
    if found is None:
        return None
    value, since = found
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    return HeldAddress(value, since)


def _contact_address(
    db: Session, tenant_id: UUID, contact_id: UUID
) -> HeldAddress | None:
    contact = db.get(CustomerContact, contact_id)
    if contact is None or contact.tenant_id != tenant_id or not contact.active:
        return None
    person = portal_auth.who_stays(db, tenant_id, contact.party_id)
    return _kept_address(db, tenant_id, person)


def _own_person(db: Session, tenant_id: UUID, account_id: UUID) -> Party | None:
    """The customer's own person; None where the customer is a company."""
    account = db.get(CustomerAccount, account_id)
    if account is None or account.tenant_id != tenant_id:
        return None
    person = db.get(Party, portal_auth.who_stays(db, tenant_id, account.party_id))
    if person is None or person.party_type != PartyType.person:
        return None
    return person


def _own_address(db: Session, tenant_id: UUID, account_id: UUID) -> HeldAddress | None:
    person = _own_person(db, tenant_id, account_id)
    return None if person is None else _kept_address(db, tenant_id, person.id)


def waiting(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """For the contacts shown: whose invitation waits for the owner of the
    address to confirm it."""
    found = db.scalars(
        select(AccessLink.record_id).where(
            AccessLink.tenant_id == scope.tenant_id,
            AccessLink.purpose == CONFIRM.code,
            AccessLink.record_id.in_(list(ids)),
            AccessLink.ended_at.is_(None),
            AccessLink.ends_at > datetime.now(UTC),
        )
    )
    return dict.fromkeys(found, "Waiting for confirmation")


def _customer_name(db: Session, tenant_id: UUID, account_id: UUID) -> str:
    return str(
        db.scalar(
            select(Party.display_name)
            .join(
                CustomerAccount,
                (CustomerAccount.tenant_id == Party.tenant_id)
                & (CustomerAccount.party_id == Party.id),
            )
            .where(CustomerAccount.tenant_id == tenant_id)
            .where(CustomerAccount.id == account_id)
        )
        or ""
    )


def _shown(db: Session, tenant_id: UUID, contact_id: UUID) -> dict[str, str] | None:
    contact = db.get(CustomerContact, contact_id)
    if contact is None or contact.tenant_id != tenant_id or not contact.active:
        return None
    person = db.get(Party, contact.party_id)
    customer = _customer_name(db, tenant_id, contact.account_id)
    if person is None or not customer:
        return None
    return {"person": person.display_name, "account_id": customer}


def _shown_own(db: Session, tenant_id: UUID, account_id: UUID) -> dict[str, str] | None:
    account = db.get(CustomerAccount, account_id)
    name = _customer_name(db, tenant_id, account_id)
    if account is None or account.tenant_id != tenant_id or not name:
        return None
    return {"display_name": name}


def _answers_for(customer: str) -> list[tuple[str, str]]:
    return [
        ("yes", f"Yes. Let me sign in and see the account of {customer}"),
        ("no", "I don't know them. Open nothing"),
    ]


def _answers(db: Session, tenant_id: UUID, contact_id: UUID) -> list[tuple[str, str]]:
    contact = db.get(CustomerContact, contact_id)
    customer = (
        "" if contact is None else _customer_name(db, tenant_id, contact.account_id)
    )
    return _answers_for(customer)


def _own_answers(
    db: Session, tenant_id: UUID, account_id: UUID
) -> list[tuple[str, str]]:
    return _answers_for(_customer_name(db, tenant_id, account_id))


def _answered(
    db: Session,
    tenant_id: UUID,
    purpose: LinkPurpose,
    record_id: UUID,
    said: Mapping[str, str],
) -> LinkDone:
    """The owner of the address, after its link and its code: the address is
    theirs, and the invitation staff pressed is given in the same go."""
    own = purpose.code == CONFIRM_OWN.code
    assert purpose.address_of is not None
    held = purpose.address_of(db, tenant_id, record_id)
    made = links_of(db, tenant_id=tenant_id, purpose=purpose.code, record_id=record_id)
    if held is None or not made or made[0].made_by is None:
        raise LinkRefused(NOT_LET_IN)
    address = normalize_email(held.address)
    try:
        if own:
            account = _account(db, tenant_id, record_id)
            person_id = account.party_id
        else:
            contact, account = _contact(db, tenant_id, record_id)
            person_id = contact.party_id
        person = portal_auth.who_stays(db, tenant_id, person_id)
        if said.get("answer") != "yes":
            end_links(
                db, tenant_id=tenant_id, purpose=purpose.code, record_id=record_id
            )
            commands.audit(
                db,
                TenantScope(tenant_id),
                made[0].made_by,
                commands.AUDIT_SIGN_IN,
                account.id,
                {"what": "not_known_at_address", "parties": [str(person_id)]},
            )
            return LinkDone(
                T("customers.invite.not_known", "Nothing was opened. Thank you.")
            )
        # asked again at the press: things may have changed since staff pressed
        if own != _own(db, tenant_id, account, person_id):
            raise ActionRefused(NOT_LET_IN)
        if not own:
            _needs_part(db, tenant_id, account, person_id)
            if _has_password(db, tenant_id, person):
                raise ActionRefused(CAN_SIGN_IN)
        access = _sign_in_of(db, tenant_id, person)
        # withdrawn since staff pressed: their yes does not open it again, unless
        # whoever pressed may open a withdrawn sign-in
        if (
            own
            and access is not None
            and not access.is_active
            and not all(
                holds(db, tenant_id, made[0].made_by, code)
                for code in ("customers.account.signin", MANAGE_USERS)
            )
        ):
            raise ActionRefused(REOPEN)
        if access is not None and access.email != address:
            raise ActionRefused(OTHER_ADDRESS)
        _not_taken(db, tenant_id, person, address)
        record_own_confirmation(
            db,
            scope=TenantScope(tenant_id),
            party_id=person,
            channel="email",
            value=address,
        )
        _let_in(db, tenant_id, account, person, address, made[0].made_by)
    except ActionRefused:
        raise LinkRefused(NOT_LET_IN) from None
    end_links(db, tenant_id=tenant_id, purpose=purpose.code, record_id=record_id)
    return LinkDone(
        T(
            "customers.invite.confirmed",
            "Confirmed. We have sent you a link to choose your password.",
        )
    )


def _confirmed(
    db: Session, tenant_id: UUID, contact_id: UUID, said: Mapping[str, str]
) -> LinkDone:
    return _answered(db, tenant_id, CONFIRM, contact_id, said)


def _own_confirmed(
    db: Session, tenant_id: UUID, account_id: UUID, said: Mapping[str, str]
) -> LinkDone:
    return _answered(db, tenant_id, CONFIRM_OWN, account_id, said)


def _act(done: Any, answers: Any) -> LinkAct:
    return LinkAct(
        T("customers.invite.confirm_press", "Send my answer"),
        done,
        fields=(
            (
                "answer",
                T("customers.invite.opens", "This opens a customer's account to you"),
                "choice",
            ),
        ),
        choices={"answer": answers},
    )


# The mail and the page show no number. It is no proof: invoices sent to the
# same mistyped mailbox carry it. The press's own reference also answers.
_NUMBER_WORDS: Final = T(
    "customers.invite.number",
    "Your customer number (it is on every invoice), or the reference we gave you"
    " by phone",
)
_NUMBER_SETTING: Final = "Ask for the customer number"
_BY_PHONE: Final = (
    " They are asked for the customer number, which the mail doesn't show: if"
    " they have no invoice yet, give them by phone the reference shown after the"
    " press."
)


def _contact_number(db: Session, tenant_id: UUID, contact_id: UUID) -> str:
    contact = db.get(CustomerContact, contact_id)
    if contact is None or contact.tenant_id != tenant_id:
        return ""
    return _number_of(db, tenant_id, contact.account_id)


def _own_number(db: Session, tenant_id: UUID, account_id: UUID) -> str:
    return _number_of(db, tenant_id, account_id)


def _number_of(db: Session, tenant_id: UUID, account_id: UUID) -> str:
    account = db.get(CustomerAccount, account_id)
    if account is None or account.tenant_id != tenant_id:
        return ""
    return account.account_number


def _numbers(db: Session, tenant_id: UUID, party_id: UUID) -> list[str]:
    """For the other presses that open the customer portal: the numbers of the
    accounts this person holds or is a contact of."""
    theirs = select(CustomerContact.account_id).where(
        CustomerContact.tenant_id == tenant_id,
        CustomerContact.party_id == party_id,
        CustomerContact.active.is_(True),
    )
    return list(
        db.scalars(
            select(CustomerAccount.account_number).where(
                CustomerAccount.tenant_id == tenant_id,
                or_(
                    CustomerAccount.party_id == party_id,
                    CustomerAccount.id.in_(theirs),
                ),
            )
        )
    )


portal_auth.numbered_by(CUSTOMER, _numbers)


CONFIRM: Final = LinkPurpose(
    code="customers.contact_address",
    title=T("customers.invite.confirm_address", "Confirm your e-mail address"),
    right="customers.account.signin",
    kind="customers.contact",
    fields=("person", "account_id"),
    show=_shown,
    address_of=_contact_address,
    act=_act(_confirmed, _answers),
    follows=INVITE_CONTACTS,
    closed_reason="Inviting contacts is switched off",
    fact_of=_contact_number,
    fact_words=_NUMBER_WORDS,
    fact_label=_NUMBER_SETTING,
    reference_fact=True,
    # an address typed just now: the link and the code prove it
    address_hours=0,
)

# The customer's own person: no switch, as inviting them never had one.
CONFIRM_OWN: Final = LinkPurpose(
    code="customers.account_address",
    title=T("customers.invite.confirm_own_address", "Confirm your own e-mail address"),
    right="customers.account.invite",
    kind="customers.customer",
    fields=("display_name",),
    show=_shown_own,
    address_of=_own_address,
    act=_act(_own_confirmed, _own_answers),
    always_open=True,
    fact_of=_own_number,
    fact_words=_NUMBER_WORDS,
    fact_label=_NUMBER_SETTING,
    reference_fact=True,
    address_hours=0,
)


def _ask_first(
    ctx: ListContext, purpose: LinkPurpose, record_id: UUID, base: str, to: str
) -> None:
    """Send the confirmation of the address; nobody gets a sign-in yet."""
    end_links(
        ctx.db, tenant_id=ctx.tenant_id, purpose=purpose.code, record_id=record_id
    )
    try:
        path = make_link(
            ctx.db,
            tenant_id=ctx.tenant_id,
            purpose=purpose.code,
            record_id=record_id,
            by=ctx.actor.id,
        )
    except LinkError:
        raise ActionRefused(NOT_LET_IN) from None
    subject = purpose.title.default
    create_dispatch(
        ctx.db,
        ctx.tenant_id,
        idempotency_key=f"contact-address:{hash_token(path)[:32]}",
        on_conflict="return_existing",
        channel="email",
        category="account.access",
        address=to,
        subject=subject,
        # the link's own value is sealed until it is sent
        text=f"{subject}\n\n{base}{{secret}}\n",
        secret=path,
        secret_until=datetime.now(UTC) + timedelta(days=purpose.days),
        template_provenance="customers:contact_address",
    )
    give_if_shown(
        "invite_to_portal",
        "Reference: give it by phone if they have no invoice yet",
        live_reference(
            ctx.db, tenant_id=ctx.tenant_id, purpose=purpose.code, record_id=record_id
        ),
    )


def _invite_person(
    ctx: ListContext,
    account: CustomerAccount,
    contact: CustomerContact | None,
    typed: str,
) -> None:
    """The one invitation. ``contact`` is None where pressed on the customer,
    for their own person."""
    db, tenant_id = ctx.db, ctx.tenant_id
    person_id = account.party_id if contact is None else contact.party_id
    own = contact is None
    if not own:
        # the customer's own person is invited on the customer: that press asks
        # both rights, this page only the sign-in one
        if _own(db, tenant_id, account, person_id):
            raise ActionRefused(OWN_HERE)
        _needs_part(db, tenant_id, account, person_id)
    person = portal_auth.who_stays(db, tenant_id, person_id)
    held_person = db.scalar(
        select(Party)
        .where(Party.tenant_id == tenant_id, Party.id == person)
        .with_for_update()  # one invitation at a time for one person
    )
    if held_person is None:
        raise ActionRefused(NOT_LET_IN)
    if held_person.party_type != PartyType.person:
        raise ActionRefused(COMPANY)
    base = app_address(db, tenant_id)
    if not base:
        raise ActionRefused(ADDRESS_NOT_SET)
    # before anybody is asked to confirm, not only before the link is mailed
    if not portal_open(db, tenant_id, CUSTOMER):
        raise ActionRefused(PORTAL_SHUT)
    if not own and _has_password(db, tenant_id, person):
        raise ActionRefused(CAN_SIGN_IN)
    confirmed = portal_auth.signin_choices(db, tenant_id, person)
    access = _sign_in_of(db, tenant_id, person)
    typed = normalize_email(typed)
    if (
        own
        and access is not None
        and not access.is_active
        and not ctx.can(("customers.account.signin", MANAGE_USERS))
    ):
        raise ActionRefused(REOPEN)
    if access is not None:
        # an address moves only by its own press, a withdrawn sign-in's too
        if typed and typed != access.email:
            raise ActionRefused(OTHER_ADDRESS)
        if access.email in confirmed:
            _let_in(db, tenant_id, account, person, access.email, ctx.actor.id)
            if own:
                _tell_others(db, tenant_id, account.id, person, access.email)
            return
        if confirmed:
            raise ActionRefused(OTHER_ADDRESS)
    elif confirmed:
        if typed and typed not in confirmed:
            raise ActionRefused(NOT_CONFIRMED)
        if not typed and contact is None and len(confirmed) > 1:
            raise ActionRefused("Choose one of: " + ", ".join(confirmed))
        _let_in(db, tenant_id, account, person, typed or confirmed[0], ctx.actor.id)
        if own:
            _tell_others(db, tenant_id, account.id, person, typed or confirmed[0])
        return
    # nothing they confirmed: the owner of the address is asked first
    purpose = CONFIRM_OWN if own else CONFIRM
    record_id = account.id if contact is None else contact.id
    found = _kept_address(db, tenant_id, person)
    if found is None:
        raise ActionRefused(OTHER_ADDRESS if access is not None else NO_ADDRESS)
    address = normalize_email(found.address)
    if typed and typed != address:
        raise ActionRefused(NOT_CONFIRMED)
    _not_taken(db, tenant_id, person, address)
    _ask_first(ctx, purpose, record_id, base, found.address)
    if own:
        _asked_said(ctx, account.id, person, address)
        _tell_others(db, tenant_id, account.id, person, address)


def _asked_said(
    ctx: ListContext, account_id: UUID, person_id: UUID, address: str
) -> None:
    """The history names who recorded the address and who invited it."""
    said: dict[str, object] = {"what": "invitation asked", "parties": [str(person_id)]}
    for _channel, value, since, by in ways_held(ctx.db, ctx.tenant_id, person_id):
        if value == address:
            said |= {
                "address_recorded": company_day(
                    ctx.db, ctx.tenant_id, since
                ).isoformat(),
                "address_recorded_by": str(by or ""),
            }
            break
    commands.audit(
        ctx.db,
        TenantScope(ctx.tenant_id),
        ctx.actor.id,
        commands.AUDIT_SIGN_IN,
        account_id,
        said,
    )


def _tell_others(
    db: Session, tenant_id: UUID, account_id: UUID, person_id: UUID, invited: str
) -> None:
    """Every other phone and e-mail held for them hears that access is being
    opened, so that an address slipped in by somebody is not the only witness.
    Once a day each."""
    subject = "Portal access is being opened for you"
    for channel, value, _since, _by in ways_held(db, tenant_id, person_id):
        if value == invited:
            continue
        mail = channel == "email"
        said = (
            f"portal-opening:{account_id}:{value}:"
            f"{company_day(db, tenant_id, datetime.now(UTC))}"
        )
        create_dispatch(
            db,
            tenant_id,
            idempotency_key=hash_token(said),
            on_conflict="return_existing",
            channel="email" if mail else "sms",
            category="account.access",
            address=value,
            subject=subject if mail else None,
            text=f"{subject}. Not you? Tell us.\n",
            template_provenance="customers:portal_opening",
        )


def invite(ctx: ListContext, contact_id: UUID, values: Mapping[str, Any]) -> None:
    """Pressed on a contact."""
    if ctx.audience != "staff":
        raise ActionRefused(NOT_FOUND)
    contact, account = _contact(ctx.db, ctx.tenant_id, contact_id)
    _invite_person(ctx, account, contact, "")


def invite_own(ctx: ListContext, account_id: UUID, typed: str) -> None:
    """Pressed on the customer: their own person."""
    if ctx.audience != "staff":
        raise ActionRefused(NOT_FOUND)
    _invite_person(ctx, _account(ctx.db, ctx.tenant_id, account_id), None, typed)


def _take_back(ctx: ListContext, purpose: LinkPurpose, record_id: UUID) -> None:
    links = [
        link
        for link in links_of(
            ctx.db,
            tenant_id=ctx.tenant_id,
            purpose=purpose.code,
            record_id=record_id,
        )
        if link.ended_at is None
    ]
    if not links:
        raise ActionRefused(NOTHING_WAITS)
    for link in links:
        take_back(
            ctx.db,
            tenant_id=ctx.tenant_id,
            link_id=link.id,
            by=ctx.actor.id,
            asked=True,
        )


def take_back_contact(
    ctx: ListContext, contact_id: UUID, values: Mapping[str, Any]
) -> None:
    """The question sent for this contact ends; its link answers like none."""
    if ctx.audience != "staff":
        raise ActionRefused(NOT_FOUND)
    contact, _ = _contact(ctx.db, ctx.tenant_id, contact_id)
    _take_back(ctx, CONFIRM, contact.id)


def take_back_own(ctx: ListContext, account_id: UUID) -> None:
    if ctx.audience != "staff":
        raise ActionRefused(NOT_FOUND)
    _take_back(ctx, CONFIRM_OWN, _account(ctx.db, ctx.tenant_id, account_id).id)


def said_before(db: Session, tenant_id: UUID, account_id: UUID) -> str:
    """What a press on the customer would do, said before it."""
    account = db.get(CustomerAccount, account_id)
    if account is None or account.tenant_id != tenant_id:
        return "-"
    person = _own_person(db, tenant_id, account_id)
    if person is None:
        return "This customer is a company: invite a contact, on the contact."
    confirmed = portal_auth.signin_choices(db, tenant_id, person.id)
    access = _sign_in_of(db, tenant_id, person.id)
    back = (
        " Their withdrawn sign-in is opened again."
        if access is not None and not access.is_active
        else ""
    )
    if access is not None and access.email in confirmed:
        return f"A link to choose a password goes to {access.email}.{back}"
    if confirmed and access is not None:
        return "They sign in with an address they have not confirmed."
    if confirmed:
        return "A link to choose a password goes to " + ", ".join(confirmed) + "."
    held = _kept_address(db, tenant_id, person.id)
    if held is None:
        return "No e-mail address is recorded for them."
    waits = any(
        link.ended_at is None and _aware(link.ends_at) > datetime.now(UTC)
        for link in links_of(
            db, tenant_id=tenant_id, purpose=CONFIRM_OWN.code, record_id=account_id
        )
    )
    recorded = f"recorded {company_day(db, tenant_id, held.since):%d %b %Y}"
    for _channel, value, _since, by in ways_held(db, tenant_id, person.id):
        if value == normalize_email(held.address) and by is not None:
            who = db.get(Party, by)
            if who is not None and who.tenant_id == tenant_id:
                recorded += f" by {who.display_name}"
            break
    return (
        ("Waiting for confirmation. " if waits else "")
        + f"They have not confirmed {held.address} ({recorded}): a link to confirm"
        " it goes there"
        " first, and no sign-in is made until they do." + back + _BY_PHONE
    )


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


__all__ = [
    "CONFIRM",
    "CONFIRM_OWN",
    "INVITE_CONTACTS",
    "REFUSALS",
    "invite",
    "invite_own",
    "said_before",
]
