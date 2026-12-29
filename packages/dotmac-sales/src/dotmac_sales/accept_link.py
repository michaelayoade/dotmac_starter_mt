"""A quote accepted by somebody without a sign-in, by a one-time link.

Two links, the same page. One that staff make and hand over themselves proves
nothing about who holds it: its code goes only to an address the customer
confirmed. One carried by the quote's own e-mail reaches that address alone:
where nothing is confirmed yet, the code goes there, and typing it confirms it.

The visitor reads the quote's figures, which don't change once it is sent, types
their name and presses. It is the customer's acceptance, as in the portal:
nobody is signed in and no right is given.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_customers import party_of
from dotmac_kernel.access_links import (
    CODES_AN_HOUR,
    HeldAddress,
    LinkAct,
    LinkDone,
    LinkError,
    LinkPurpose,
    LinkRefused,
    end_links,
    links_of,
    make_link,
    visit,
)
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import ConflictError, ForbiddenError
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.outside_switches import link_open
from dotmac_kernel.page_addresses import app_address
from dotmac_kernel.record_actions import ShownOnce, carry_on_ground, give
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import STAFF
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import merged_from, record_own_confirmation, ways_seen
from dotmac_template_studio import email_address
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from dotmac_sales import definitions
from dotmac_sales.contracts import InvalidSalesTransition, QuoteStatus, SalesConflict
from dotmac_sales.models import LeadEnquiry, Quote
from dotmac_sales.service import lead_party

PURPOSE: Final = "sales.quote_accept"
#: The link the quote's own e-mail carries.
MAILED_PURPOSE: Final = "sales.quote_mailed"
#: Enquiries whose address the person typed themselves. One staff typed, from a
#: conversation or by hand, is not among them.
_SELF_GIVEN: Final = ("form", "lead_form")
#: Held "since always": nothing to wait for.
_AT_ONCE: Final = datetime(1970, 1, 1, tzinfo=UTC)

#: ``(db, tenant_id, party_id)``: the address that person confirmed as their own,
#: or None. Filled by a composition; without it no link is made.
ADDRESS: Final[list[Callable[[Any, UUID, UUID], HeldAddress | None]]] = []

#: ``(db, tenant_id, quote_id)``: the PDF as it was sent. Filled where quotes are
#: issued as documents.
PDF: Final[list[Callable[[Any, UUID, UUID], bytes | None]]] = []

_DONE: Final = T("sales.accept_link.done", "Accepted. Thank you.")
_GONE: Final = T("sales.accept_link.gone", "This can no longer be accepted.")
_NAME: Final = T("sales.accept_link.name", "Type your full name.")
_NO_PDF: Final = T(
    "sales.accept_link.no_pdf",
    "The quote can't be read, so it can't be accepted here. Ask for it again.",
)
_PROVISIONAL: Final = T("sales.accept_link.provisional", "provisional")


def _party(db: Session, quote: Quote) -> UUID | None:
    """Whose quote it is."""
    if quote.customer_id is not None:
        return party_of(db, quote.tenant_id, quote.customer_id)
    return lead_party(quote.lead)


def _open(quote: Quote | None, tenant_id: UUID) -> bool:
    if (
        quote is None
        or quote.tenant_id != tenant_id
        or quote.status != QuoteStatus.SENT.value
    ):
        return False
    ends = quote.expires_at
    if ends is not None and ends.tzinfo is None:
        ends = ends.replace(tzinfo=UTC)
    return ends is None or ends >= datetime.now(UTC)


def _show(db: Session, tenant_id: UUID, quote_id: UUID) -> Mapping[str, Any] | None:
    quote = db.get(Quote, quote_id)
    if quote is None or not _open(quote, tenant_id):
        return None
    shown = {name: getattr(quote, name) for name in _FIELDS}
    said = f"{quote.currency} {quote.total}"
    if quote.price_provisional:
        said = f"{said} ({_PROVISIONAL.default})"
    shown["total"] = said
    return shown


def _address(db: Session, tenant_id: UUID, quote_id: UUID) -> HeldAddress | None:
    quote = db.get(Quote, quote_id)
    if quote is None or not _open(quote, tenant_id) or not ADDRESS:
        return None
    party = _party(db, quote)
    return None if party is None else ADDRESS[0](db, tenant_id, party)


def _made_by_their_enquiry(
    db: Session, tenant_id: UUID, quote: Quote, party_id: UUID, address: str
) -> bool:
    """The address the person came in by: their own enquiry behind this quote
    made them and it, in one save, and nobody was put together with them since.
    An enquiry that only holds the same words (a stranger's that joined the
    lead, or one filled in after staff typed the address) is not that."""
    if quote.lead_id is None:
        return False
    if merged_from(db, tenant_id, party_id):
        return False
    # the enquiry's save wrote both rows: one database time
    ways = ways_seen(tenant_id).subquery()
    made = db.scalar(
        select(ways.c.id)
        .join(
            LeadEnquiry,
            and_(
                LeadEnquiry.tenant_id == ways.c.tenant_id,
                LeadEnquiry.created_at == ways.c.created_at,
                func.lower(LeadEnquiry.email) == ways.c.value,
            ),
        )
        .where(
            ways.c.party_id == party_id,
            ways.c.channel == "email",
            ways.c.value == address,
            LeadEnquiry.lead_id == quote.lead_id,
            LeadEnquiry.method.in_(_SELF_GIVEN),
        )
        .limit(1)
    )
    return made is not None


def _held_since(
    db: Session, tenant_id: UUID, party_id: UUID, address: str
) -> datetime | None:
    """Since when this address has stood as it is: any change to it starts the
    wait again."""
    ways = ways_seen(tenant_id).subquery()
    since = db.scalar(
        select(ways.c.changed_at).where(
            ways.c.party_id == party_id,
            ways.c.channel == "email",
            ways.c.value == address,
        )
    )
    if since is None:
        person = db.get(Party, party_id)
        if person is None or (person.email or "").strip().lower() != address:
            return None
        since = person.updated_at
    return since if since.tzinfo else since.replace(tzinfo=UTC)


def _mailed_to(db: Session, tenant_id: UUID, quote_id: UUID) -> HeldAddress | None:
    """Where the code of the link in the quote's e-mail goes. Somebody with a
    confirmed address: there, as for every link. Else the address the quote
    goes to: at once where they came in by it, else after the company's
    wait. Where the confirmed address is the one they came in by, proving it
    does not start the wait again: a corrected quote's link goes out at once."""
    quote = db.get(Quote, quote_id)
    if quote is None or not _open(quote, tenant_id) or not ADDRESS:
        return None
    party = _party(db, quote)
    if party is None:
        return None
    if confirmed := ADDRESS[0](db, tenant_id, party):
        theirs = confirmed.address.strip().lower()
        if _made_by_their_enquiry(db, tenant_id, quote, party, theirs):
            return HeldAddress(confirmed.address, _AT_ONCE)
        return confirmed
    address = (email_address(db, tenant_id, party) or "").strip().lower()
    if not address:
        return None
    if _made_by_their_enquiry(db, tenant_id, quote, party, address):
        return HeldAddress(address, _AT_ONCE)
    since = _held_since(db, tenant_id, party, address)
    return None if since is None else HeldAddress(address, since)


def _proved(db: Session, tenant_id: UUID, quote_id: UUID, address: str) -> None:
    quote = db.get(Quote, quote_id)
    party = None if quote is None else _party(db, quote)
    # a quote is no way to "confirmed by themselves" for an address somebody
    # else may have put there: that also opens payslips, contracts and portal
    # invitations. After its day such an address accepts, and stays unconfirmed.
    if party is not None and _made_by_their_enquiry(
        db, tenant_id, quote, party, address
    ):
        record_own_confirmation(
            db,
            scope=TenantScope(tenant_id),
            party_id=party,
            channel="email",
            value=address,
        )


def _pdf(db: Session, tenant_id: UUID, quote_id: UUID) -> tuple[bytes, str] | None:
    content = PDF[0](db, tenant_id, quote_id) if PDF else None
    return None if content is None else (content, "application/pdf")


def _person(db: Session, tenant_id: UUID, quote_id: UUID) -> UUID | None:
    quote = db.get(Quote, quote_id)
    if quote is None or not _open(quote, tenant_id):
        return None
    return _party(db, quote)


def _accept(
    db: Session, tenant_id: UUID, quote_id: UUID, given: Mapping[str, str]
) -> LinkDone:
    name = given.get("name", "").strip()
    if not name:
        raise LinkRefused(_NAME)
    quote = db.scalar(select(Quote).where(Quote.id == quote_id))
    if quote is None or not _open(quote, tenant_id):
        raise LinkRefused(_GONE)
    seen = visit()
    if seen is None:
        raise LinkRefused(_GONE)
    # nobody accepts what they can't read
    if _pdf(db, tenant_id, quote_id) is None:
        raise LinkRefused(_NO_PDF)
    # written while the quote is still open (an accepted one never changes); a
    # refusal below takes it back with the rest
    quote.accepted_typed_name = name[:200]
    ctx = ListContext(
        db, tenant_id, None, str(seen.person_id), datetime.now(UTC), audience=STAFF
    )
    # a status changes only inside a command: the link is its ground. What
    # follows an acceptance (the account) follows it as after the portal's
    try:
        carry_on_ground(
            ctx,
            Quote,
            "accept_by_link",
            quote_id,
            seen.link_id,
            key=Key("form", f"accept_link:{seen.link_id}"),
        )
    except (
        InvalidSalesTransition,
        SalesConflict,
        ActionRefused,
        ConflictError,
        ForbiddenError,
    ):
        raise LinkRefused(_GONE) from None
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="service",
        actor_id=seen.purpose,
        action="sales.quote.accepted_by_link",
        entity_type="sales.quote",
        entity_id=str(quote_id),
        details={"typed_name": name[:200]},
    )
    return LinkDone(_DONE)


_FIELDS: Final = (
    "number",
    "subtotal",
    "discount_amount",
    "tax_total",
    "total",
    "expires_at",
)

ACCEPT: Final = LinkPurpose(
    code=PURPOSE,
    title=T("sales.accept_link.title", "Quote to accept"),
    right="sales.quote.send",
    kind="quote",
    fields=_FIELDS,
    show=_show,
    address_of=_address,
    documents={"quote": (T("sales.accept_link.pdf", "Quote (PDF)"), _pdf)},
    act=LinkAct(
        T("sales.accept_link.press", "I accept this quote"),
        _accept,
        person=_person,
        commands=("sales.quote.accept_by_link",),
        fields=(("name", T("sales.accept_link.your_name", "Your full name"), "text"),),
    ),
)


MAILED: Final = replace(
    ACCEPT,
    code=MAILED_PURPOSE,
    title=T("sales.accept_link.mailed", "Quote to accept, from its e-mail"),
    address_of=_mailed_to,
    proved=_proved,
)


def mail_link(ctx: ListContext, quote_id: UUID) -> str:
    """The path of the link the quote's e-mail carries, or empty where none may
    be made: the quote goes out either way. Earlier ones end."""
    end_links(
        ctx.db, tenant_id=ctx.tenant_id, purpose=MAILED_PURPOSE, record_id=quote_id
    )
    if ctx.actor is None:
        return ""
    try:
        return make_link(
            ctx.db,
            tenant_id=ctx.tenant_id,
            purpose=MAILED_PURPOSE,
            record_id=quote_id,
            by=ctx.actor.id,
        )
    except LinkError:
        return ""


def switched_on(ctx: ListContext) -> bool:
    """Whether the company lets a quote's e-mail carry a link at all."""
    return link_open(ctx.db, ctx.tenant_id, MAILED)


def sent_too_often(ctx: ListContext, quote_id: UUID) -> bool:
    """A quote gets at most as many mailed links in an hour as one link may
    send codes: the kernel's limit, so nobody's mailbox is filled."""
    most = int(resolve(ctx.db, CODES_AN_HOUR, tenant_id=ctx.tenant_id))
    since = datetime.now(UTC) - timedelta(hours=1)
    made = links_of(
        ctx.db, tenant_id=ctx.tenant_id, purpose=MAILED_PURPOSE, record_id=quote_id
    )
    return sum(1 for one in made if _aware(one.created_at) > since) >= most


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A link for this quote, shown once to who made it."""
    base = app_address(ctx.db, ctx.tenant_id)
    if not base:
        raise ActionRefused(definitions.NO_APP_ADDRESS)
    if _address(ctx.db, ctx.tenant_id, record_id) is None:
        raise ActionRefused(definitions.NO_ACCEPT_LINK)

    def shown() -> ShownOnce:
        try:
            path = make_link(
                ctx.db,
                tenant_id=ctx.tenant_id,
                purpose=PURPOSE,
                record_id=record_id,
                by=ctx.actor.id,
            )
        except LinkError:
            raise ActionRefused(definitions.NO_ACCEPT_LINK) from None
        return ShownOnce("Link to accept", base + path)

    give("accept_link", shown)


__all__ = [
    "ACCEPT",
    "ADDRESS",
    "MAILED",
    "MAILED_PURPOSE",
    "PDF",
    "PURPOSE",
    "mail_link",
    "make",
]
