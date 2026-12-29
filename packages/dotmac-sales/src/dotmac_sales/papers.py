"""A quote as a PDF, sent to the customer.

``module`` here is Sales with the templates and rendering modules: "Send" on a
draft quote then issues its PDF and sends it by the messages road, in one save,
and only then is the quote sent. The layout is the template ``sales.quote``
(channel email, its HTML part) where one is published; else a plain one. Who
got the message, and whether it arrived, is in the messages list. The app says
where files are kept: ``install_quote_papers``.
"""

from __future__ import annotations

import html
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_customers import party_of
from dotmac_document_rendering import (
    ACCESS_POINT,
    IssuedAccess,
    IssuedFiles,
    IssueError,
    IssueRequest,
    MadePdf,
    issue_document,
    list_issued_documents,
    make_pdf,
    newest_documents,
    reprint_document,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.delivery_providers import AttachmentRef
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.models import Party
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.open_pages import OpenPage
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_template_studio import (
    NOTICE_POINT,
    RECIPIENT_POINT,
    NoticeType,
    RecipientSource,
    RenderContext,
    email_address,
    messages_said,
    raise_notice,
    register_contexts,
    render_published_parts,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_sales import (
    accept_link,
    consent_confirm,
    definitions,
    intake,
    messages,
    plan_link,
    public_places,
    served,
    served_stop,
)
from dotmac_sales.contracts import QuoteStatus
from dotmac_sales.intake import ALL_RESOURCES
from dotmac_sales.manifest import DECLARED
from dotmac_sales.models import LeadEnquiry, Quote
from dotmac_sales.service import lead_party

__all__ = ["QUOTE_SENT", "install_quote_papers", "module", "with_papers"]

_TEMPLATE: Final = "sales.quote"
_HEAD: Final = (
    "number",
    "customer",
    "currency",
    "subtotal",
    "discount",
    "tax",
    "total",
    "valid_until",
)
_LINE: Final = ("description", "quantity", "unit_price", "amount")
QUOTE_SENT: Final = NoticeType(
    code="sales.quote_sent",
    label="Quote",
    variables=("number", "link"),
    audiences=("recipient",),
    outside=("recipient",),
    channels=("email",),
    stale_after_hours=0,
    late_too=True,
    # the PDF goes out also where no link can be made
    needs_link=False,
    sample={"number": "Q-1", "link": "https://example.test/link#1"},
)
#: The link alone, sent again by staff. Only the customer gets it.
QUOTE_LINK: Final = NoticeType(
    code="sales.quote_accept_link",
    label="Link to accept a quote, sent again",
    variables=("number", "link"),
    audiences=("recipient",),
    outside=("recipient",),
    channels=("email",),
    stale_after_hours=0,
    sample={"number": "Q-1", "link": "https://example.test/link#1"},
)
register_contexts(
    RenderContext(
        _TEMPLATE, variables=_HEAD, lists={"lines": _LINE}, description="A quote"
    )
)

_NO_FILES: Final = T("sales.papers.files", "Files are not set up for quotes")
_NO_PERSON: Final = T(
    "sales.papers.recipient",
    "The quote names nobody to send to, or they have no e-mail address",
)
_NOT_MADE: Final = T("sales.papers.not_made", "The PDF could not be made")

_installed: list[tuple[IssuedFiles, Callable[[str], MadePdf]]] = []


QUOTE_SENT_TEXT: Final = MessageText(
    QUOTE_SENT.code, "Your quote {number}", "Quote {number} is attached.\n{link}"
)


QUOTE_LINK_TEXT: Final = MessageText(
    QUOTE_LINK.code,
    "Accept your quote {number}",
    "You can accept quote {number} here:\n{link}",
)


def install_quote_papers(
    files: IssuedFiles, *, make: Callable[[str], MadePdf] = make_pdf
) -> None:
    _installed[:] = [(files, make)]


def _sent_pdf(db: Any, tenant_id: UUID, quote_id: UUID) -> bytes | None:
    """The newest PDF issued for the quote, as issued."""
    if not _installed:
        return None
    scope = TenantScope(tenant_id)
    issued = list_issued_documents(
        db, scope=scope, record_type="sales.quote", record_id=quote_id, limit=1
    )
    if not issued:
        return None
    try:
        return reprint_document(
            db, scope=scope, document_id=issued[0].id, files=_installed[0][0]
        )
    except IssueError:
        return None


accept_link.PDF[:] = [_sent_pdf]


def _recipient(ctx: ListContext, quote: Quote) -> Party:
    party_id: Any = None
    if quote.customer_id is not None:
        party_id = party_of(ctx.db, ctx.tenant_id, quote.customer_id)
    else:
        party_id = lead_party(quote.lead)
    party = None if party_id is None else ctx.db.get(Party, party_id)
    if party is None or party.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NO_PERSON)
    return party


def _values(db: Session, quote: Quote, customer: str) -> dict[str, Any]:
    return {
        "number": quote.number,
        "customer": customer,
        "currency": quote.currency,
        "subtotal": str(quote.subtotal),
        "discount": str(quote.discount_amount),
        "tax": str(quote.tax_total),
        "total": str(quote.total),
        "valid_until": ""
        if quote.expires_at is None
        else str(company_day(db, quote.tenant_id, quote.expires_at)),
        "lines": [
            {name: str(getattr(line, name)) for name in _LINE} for line in quote.lines
        ],
    }


def _plain(values: Mapping[str, Any]) -> str:
    def cells(row: Mapping[str, str], tag: str = "td") -> str:
        return "".join(f"<{tag}>{html.escape(row[n])}</{tag}>" for n in _LINE)

    titles = dict(zip(_LINE, ("Item", "Quantity", "Price", "Amount"), strict=True))
    totals = "".join(
        f"<p>{label}: {html.escape(values['currency'])} {html.escape(values[name])}</p>"
        for name, label in (
            ("subtotal", "Subtotal"),
            ("discount", "Discount"),
            ("tax", "Tax"),
            ("total", "Total"),
        )
    )
    until = values["valid_until"]
    return (
        "<!doctype html><meta charset='utf-8'>"
        f"<h1>Quote {html.escape(values['number'])}</h1>"
        f"<p>{html.escape(values['customer'])}</p>"
        + (f"<p>Valid until {html.escape(until)}</p>" if until else "")
        + f"<table><tr>{cells(titles, 'th')}</tr>"
        + "".join(f"<tr>{cells(row)}</tr>" for row in values["lines"])
        + f"</table>{totals}"
    )


def _layout(ctx: ListContext, values: Mapping[str, Any]) -> tuple[str, str]:
    """The page, and which layout drew it."""
    try:
        made = render_published_parts(ctx.db, ctx.tenant_id, _TEMPLATE, "email", values)
    except (NotFoundError, ConflictError):
        return _plain(values), "built-in"
    return (made.html, made.ref) if made.html else (_plain(values), "built-in")


def _send(
    ctx: ListContext, record_id: UUID, reason: str, values: Mapping[str, Any]
) -> None:
    """PDF, message and status in one save: a refusal leaves a draft."""
    quote = definitions._own(ctx, Quote, record_id)
    if quote.status != QuoteStatus.DRAFT.value:
        raise ActionRefused(definitions._NOT_NOW)
    if not _installed:
        raise ActionRefused(_NO_FILES)
    files, make = _installed[0]
    definitions._totals(ctx, quote)  # the VAT of the day it is sent
    ctx.db.flush()
    party = _recipient(ctx, quote)
    page, drawn = _layout(ctx, _values(ctx.db, quote, party.display_name))
    key = values["key"]
    name = f"{quote.number}.pdf"
    try:
        issued = issue_document(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            request=IssueRequest(
                request_key=f"sales.quote:{quote.id}:{getattr(key, 'value', key)}",
                record_type="sales.quote",
                record_id=quote.id,
                template_code=_TEMPLATE,
                template_version="1",
                layout_ref=drawn,
                issued_by=UUID(str(ctx.actor_id)),
                issued_at=ctx.now,
                filename=name,
            ),
            render=lambda _number: make(page),
            files=files,
        )
    except (IssueError, ValueError) as error:
        raise ActionRefused(_NOT_MADE) from error
    # sent before the message is made: a link is made only for a sent quote,
    # and a refusal below takes all of it back
    definitions._to(QuoteStatus.SENT)(ctx, record_id, reason, values)
    sent = raise_notice(
        ctx.db,
        ctx.tenant_id,
        QUOTE_SENT,
        key=f"sales.quote_sent:{issued.id}",
        values={"number": quote.number, "link": accept_link.mail_link(ctx, quote.id)},
        audiences={"recipient": (party.id,)},
        attachments=(
            AttachmentRef("issued_document", str(issued.id), name, "application/pdf"),
        ),
        about=("sales.quote", quote.id),
    )
    if not sent:
        raise ActionRefused(_NO_PERSON)


def _send_link_again(ctx: ListContext, record_id: UUID) -> None:
    """A new mailed link for a sent quote, never shown. The row is held, so of
    two presses at once the second ends the first one's link."""
    quote = ctx.db.scalar(
        select(Quote)
        .where(Quote.tenant_id == ctx.tenant_id, Quote.id == record_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if quote is None or quote.status != QuoteStatus.SENT.value:
        raise ActionRefused(definitions._NOT_NOW)
    if accept_link.sent_too_often(ctx, record_id):
        raise ActionRefused(definitions.LINK_TOO_OFTEN)
    party = _recipient(ctx, quote)
    link = accept_link.mail_link(ctx, record_id)
    if not link:
        raise ActionRefused(definitions.LINK_NOT_YET)
    sent = raise_notice(
        ctx.db,
        ctx.tenant_id,
        QUOTE_LINK,
        key=f"{QUOTE_LINK.code}:{quote.id}:{uuid4().hex}",
        values={"number": quote.number, "link": link},
        audiences={"recipient": (party.id,)},
        about=("sales.quote", quote.id),
    )
    if not sent:
        raise ActionRefused(definitions.LINK_NOT_SENT)


definitions.SEND_LINK_AGAIN[:] = [(accept_link.switched_on, _send_link_again)]


def _delivery(db: Any, tenant_id: UUID, ids: Any) -> dict[Any, str]:
    """What became of the message of each quote's latest PDF. A notice message
    is no record kind, so it is read, not linked."""
    said: dict[Any, str] = {}
    latest = newest_documents(
        db,
        scope=TenantScope(tenant_id),
        record_type="sales.quote",
        record_ids=list(ids),
    )
    keys = {f"sales.quote_sent:{d}": q for q, d in latest.items()}
    for key, status, reason in messages_said(db, tenant_id, QUOTE_SENT.code, keys):
        said[keys[key]] = f"{status} ({reason})" if reason else status
    return said


definitions.DELIVERY_SAID[:] = [_delivery]


def _goes_to(db: Any, tenant_id: UUID, ids: Any) -> dict[Any, str]:
    """The address a draft or sent quote's e-mail goes to, whether its owner
    confirmed it, and where the accept code goes if that is another one."""
    said: dict[Any, str] = {}
    for quote in db.scalars(
        select(Quote).where(
            Quote.tenant_id == tenant_id,
            Quote.id.in_(list(ids)),
            Quote.status.in_((QuoteStatus.DRAFT.value, QuoteStatus.SENT.value)),
        )
    ):
        party = accept_link._party(db, quote)
        if party is None:
            continue
        address = (email_address(db, tenant_id, party) or "").strip()
        if not address:
            said[quote.id] = "No e-mail address"
            continue
        held = accept_link.ADDRESS[0] if accept_link.ADDRESS else None
        confirmed = None if held is None else held(db, tenant_id, party)
        if confirmed is None:
            said[quote.id] = f"{address} (not confirmed)"
        elif confirmed.address.casefold() == address.casefold():
            said[quote.id] = f"{address} (confirmed)"
        else:
            said[quote.id] = (
                f"{address} (not confirmed). The accept code goes to "
                f"{confirmed.address}"
            )
    return said


definitions.GOES_TO[:] = [_goes_to]


_STOP: Final = "Stop the served notice by its link"
_STOP_PAGES: Final = (
    OpenPage("GET", served_stop.PATH, _STOP, per_address=(300, 900), uncounted="allow"),
    OpenPage(
        "GET",
        f"{served_stop.PATH}/page.js",
        _STOP,
        per_address=(300, 900),
        uncounted="allow",
    ),
    *(
        OpenPage(
            "POST",
            f"{served_stop.PATH}/{step}",
            _STOP,
            per_address=(120, 900),
            per_visitor=(60, 900),
            max_bytes=65536,
            form="csrf",
            uncounted="allow",
        )
        for step in ("open", "stop")
    ),
)


_LINK_PAGE: Final = SettingsPageSpec(
    code="sales.link",
    title=T("sales.settings.link", "Link to accept a quote"),
    group="sales",
    fields=tuple(
        SettingsField(
            "auth",
            spec.key,
            "number",
            section="link",
            checks=(),
        )
        for purpose in (accept_link.ACCEPT, accept_link.MAILED)
        for spec in purpose.settings()
    ),
    sections=(SettingsSection("link", T("sales.settings.link_section", "Link")),),
    search=("accept", "link"),
    read="sales.settings.read",
    manage="sales.settings.manage",
)


def _keep_papers(files: Any) -> None:
    if not _installed:  # an application's own stays
        install_quote_papers(files)


_ASK_SOURCE: Final = "sales.yes_ask"
#: contact channel -> message channel
_SENT_BY: Final = {
    "email": "email",
    "phone": "sms",
    "sms": "sms",
    "whatsapp": "whatsapp",
}
_SAID_AS: Final = {"email": "e-mail", "sms": "text message", "whatsapp": "WhatsApp"}


def _confirm_notice(sent_by: str, label: str) -> NoticeType:
    def still(db: Any, tenant_id: UUID, key: str) -> str | None:
        enquiry_id = UUID(key.rpartition(":")[2])
        found = any(
            consent_confirm.still_asked(db, tenant_id, enquiry_id, slot)
            for slot, by in _SENT_BY.items()
            if by == sent_by
        )
        return None if found else "no_longer_asked"

    return NoticeType(
        code=f"sales.confirm_yes_{sent_by}",
        label=label,
        variables=("link", "day"),
        audiences=("recipient",),
        outside=("recipient",),
        channels=(sent_by,),
        sample={"link": "https://example.test/link/show#1", "day": "2026-01-02"},
        must_check=True,
        still_valid=still,
    )


#: by the message's channel
_CONFIRM: Final = {
    "email": _confirm_notice("email", "Confirm a yes, by e-mail"),
    "sms": _confirm_notice("sms", "Confirm a yes, by text message"),
    "whatsapp": _confirm_notice("whatsapp", "Confirm a yes, by WhatsApp"),
}


def _confirm_address(
    db: Any, tenant_id: UUID, enquiry_id: UUID, slot: str, channel: str
) -> str | None:
    if _SENT_BY.get(slot) != channel:
        return None
    return consent_confirm.still_asked(db, tenant_id, enquiry_id, slot)


class _ConfirmSender:
    def send(
        self, db: Any, tenant_id: UUID, channel: str, enquiry_id: UUID, link: str
    ) -> int:
        notice = _CONFIRM[_SENT_BY[channel]]
        received = db.get(LeadEnquiry, enquiry_id).received_at
        return raise_notice(
            db,
            tenant_id,
            notice,
            key=f"{notice.code}:{enquiry_id}",
            values={"link": link, "day": f"{received:%Y-%m-%d}"},
            addresses=((_ASK_SOURCE, enquiry_id, channel),),
        )


_PLAN_CHOICE_FIELDS: Final = (
    SettingsField(
        "sales",
        "plan_choice",
        "switch",
        section="plan_choice",
        checks=(),
    ),
    SettingsField(
        "sales",
        "plan_choice_limit",
        "number",
        section="plan_choice",
        checks=(),
    ),
    SettingsField(
        "sales",
        "plan_choice_open_orders",
        "number",
        section="plan_choice",
        checks=(),
    ),
    SettingsField(
        "sales",
        "plan_choice_unpaid_days",
        "number",
        section="plan_choice",
        checks=(),
    ),
    SettingsField(
        "sales",
        "plan_choice_close_days",
        "number",
        section="plan_choice",
        checks=(),
    ),
    SettingsField(
        "sales",
        "plan_choice_links_a_day",
        "number",
        section="plan_choice",
        checks=(),
    ),
    SettingsField(
        "sales",
        "plan_choice_orders_a_day",
        "number",
        section="plan_choice",
        checks=(),
    ),
    SettingsField(
        "sales",
        "plan_choice_not_included",
        "text",
        section="plan_choice",
        checks=(),
    ),
    *(
        SettingsField(
            "auth",
            spec.key,
            "number",
            section="plan_choice",
            checks=(),
        )
        for spec in plan_link.CHOICE.settings()
    ),
)


def with_papers(declared: Mapping[str, Any]) -> dict[str, Any]:
    """``declared``, with a quote that is sent as a PDF."""
    definitions.supply("quote", "send", _send)
    definitions.MAKE_ACCEPT_LINK[:] = [accept_link.make]
    if not definitions.ACCEPTED:
        definitions.ACCEPTED.append(messages.quote_accepted)
        definitions.REJECTED.append(messages.quote_rejected)
        intake.TAKEN.append(messages.enquiry_taken)
        intake.YES_ASKED.append(consent_confirm.ask)
        consent_confirm.SENDER[:] = [_ConfirmSender()]
        public_places.ASKED.append(served.asked)
        public_places.CAN_TELL.append(served.can_tell)
        definitions.ASKED_WHO.append(messages.who_asked)
    return {
        **declared,
        "link_purposes": (
            *declared.get("link_purposes", ()),
            *consent_confirm.PURPOSES,
            accept_link.ACCEPT,
            accept_link.MAILED,
            plan_link.CHOICE,
        ),
        "settings_pages": (
            *(
                replace(
                    page,
                    fields=(
                        *page.fields,
                        *(
                            SettingsField(
                                spec.domain.value,
                                spec.key,
                                "number",
                                section="yes",
                                checks=(),
                            )
                            for purpose in consent_confirm.PURPOSES
                            for spec in purpose.settings()
                        ),
                        *_PLAN_CHOICE_FIELDS,
                    ),
                    sections=(
                        *page.sections,
                        SettingsSection(
                            "plan_choice",
                            T("sales.settings.plan_choice", "Choosing a plan"),
                        ),
                    ),
                )
                if page.code == "sales.general"
                else page
                for page in declared["settings_pages"]
            ),
            _LINK_PAGE,
        ),
        "api_routers": (*declared.get("api_routers", ()), served_stop.router),
        "open_pages": (*declared.get("open_pages", ()), *_STOP_PAGES),
        "jobs": (
            *declared.get("jobs", ()),
            JobSpec(
                code="ask_waiting_yes",
                handler="dotmac_sales.consent_confirm:ask_waiting_job",
                plane=ModulePlane.TENANT,
                interval_seconds=86400,
                mode="own_session",
            ),
            JobSpec(
                code="tell_when_served",
                handler="dotmac_sales.served:tell_job",
                permissions=("sales.lead.tell",),
                plane=ModulePlane.TENANT,
                interval_seconds=86400,
                mode="own_session",
            ),
            # exactly the rights of the two steps it carries out
            JobSpec(
                code="accept_plan_choices",
                handler="dotmac_sales.plan_link:accept_choices",
                permissions=(
                    "sales.quote.accept_choice",
                    "customers.account.close_unused",
                ),
                plane=ModulePlane.TENANT,
                interval_seconds=60,
                mode="own_session",
            ),
            JobSpec(
                code="remind_quiet_leads",
                handler="dotmac_sales.messages:remind_quiet_leads_job",
                plane=ModulePlane.TENANT,
                interval_seconds=86400,
                mode="own_session",
            ),
            JobSpec(
                code="ask_to_sign",
                handler="dotmac_sales.messages:ask_to_sign_job",
                plane=ModulePlane.TENANT,
                interval_seconds=3600,
                mode="own_session",
            ),
        ),
        "dependencies": (
            *declared["dependencies"],
            "document_rendering",
            "template_studio",
        ),
        "contributions": (
            *declared.get("contributions", ()),
            Contribution(
                "document_rendering.files_wanted", Partner("sales", _keep_papers)
            ),
            Contribution(NOTICE_POINT, QUOTE_SENT),
            Contribution(MESSAGE_TEXTS_POINT, QUOTE_SENT_TEXT),
            Contribution(NOTICE_POINT, QUOTE_LINK),
            Contribution(MESSAGE_TEXTS_POINT, QUOTE_LINK_TEXT),
            *(Contribution(MESSAGE_TEXTS_POINT, text) for text in messages.TEXTS),
            *(Contribution(NOTICE_POINT, notice) for notice in messages.NOTICES),
            *(Contribution(NOTICE_POINT, notice) for notice in _CONFIRM.values()),
            *(
                Contribution(
                    MESSAGE_TEXTS_POINT,
                    MessageText(
                        notice.code,
                        "Please confirm",
                        consent_confirm.text(_SAID_AS[sent_by]),
                        sent_by,
                    ),
                )
                for sent_by, notice in _CONFIRM.items()
            ),
            Contribution(
                RECIPIENT_POINT,
                RecipientSource(_ASK_SOURCE, address=_confirm_address),
            ),
            Contribution(NOTICE_POINT, plan_link.NOTICE),
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(plan_link.NOTICE.code, "Choose your plan", plan_link.TEXT),
            ),
            Contribution(
                RECIPIENT_POINT,
                RecipientSource(plan_link.SOURCE, address=plan_link.address_to),
            ),
            *(
                Contribution(MESSAGE_TEXTS_POINT, text)
                for text in messages.SERVED_TEXTS
            ),
            *(Contribution(NOTICE_POINT, notice) for notice in messages.SERVED_NOTICES),
            Contribution(
                ACCESS_POINT,
                IssuedAccess("sales.quote", "Quote", "sales.quote.read"),
            ),
        ),
    }


module: ModuleManifest = module_manifest(*ALL_RESOURCES, **with_papers(DECLARED))
