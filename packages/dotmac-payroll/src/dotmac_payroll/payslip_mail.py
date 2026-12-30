"""Composed beside payroll's payslip documents: a posted payslip by e-mail, the
PDF attached. A colleague's confirmation never counts.

With a sign-in: to an address the person confirmed from it. A work mailbox the
employer recorded, the first one too, waits until they have confirmed it.
Without one: only to the employer's recorded address, once a confirmation link
sent there has been answered with the code and the last four digits of their own
salary account; until then the payslip is given by hand. A link is made once for
a recorded address; after that only by a person recording it again. A changed
address is told to the old one when it is recorded.

A file that waits, or is sent again by a person, is asked the same as when it
was made. Where it would not be made for that address now, it is not sent and
the run's page says why. The hourly job makes one new message for each one
taken back, once it would send again."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from dotmac_document_rendering import ATTACHMENT_KIND, newest_documents
from dotmac_kernel import access_holds
from dotmac_kernel.access_links import (
    HeldAddress,
    LinkAct,
    LinkDone,
    LinkError,
    LinkPurpose,
    LinkRefused,
    end_links,
    links_of,
    make_link,
)
from dotmac_kernel.audit import AuditEvent, write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.delivery import DeliveryDeferred
from dotmac_kernel.delivery_dispatch import (
    create_dispatch,
    find_dispatch_by_key,
    register_send_check,
)
from dotmac_kernel.delivery_models import DISPATCH_PENDING, CommunicationDispatch
from dotmac_kernel.delivery_providers import AttachmentRef
from dotmac_kernel.display import company_day
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.models import AccessLink, Party
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.notice_road import (
    NOTICE_DECLARATIONS_POINT,
    NoticeDeclaration,
    raise_notice,
)
from dotmac_kernel.record_secrets import open_secret_of
from dotmac_kernel.role_rights import current_staff
from dotmac_kernel.settings_crypto import SealedValueError
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import audit_words
from dotmac_party import (
    addresses_by_employer,
    confirmed_addresses,
    held_by_another_since,
)
from dotmac_people import (
    ADDRESS_RECORDED,
    DETAILS_MISSING,
    FINAL_PAPERS_ADDRESS,
    HOURLY_WORK,
    MAIL_PAYSLIPS,
    AddressRecorded,
    DetailsMissing,
    HourlyWork,
    PayslipStaff,
    company_mail_domains,
    masked_address,
    payslip_address,
    signs_in,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payroll import documents, pay
from dotmac_payroll.models import PayrollCalculation, PayrollRun
from dotmac_payroll.ports import PAYSLIP_ROADS, PayslipRoad
from dotmac_payroll.records import PayAccount, Payslip
from dotmac_payroll.settings import MAIL_DAYS

_LOG = logging.getLogger(__name__)

_APPROVES = "payroll.pay_account.approve"
_MAIL_KEY = "payslip-mail:"
#: A file that waited and was not sent: kept on the payslip, without an address.
_WITHHELD = "people_payslip_mail.withheld"
_SLIP = "payslip"
_LEFT = "left"
_SUSPENDED = "suspended"
_WHY = {
    _LEFT: "they no longer work here",
    "address": "the address it was made for is no longer the one to use",
    "off": "payslips by e-mail are switched off",
    "reversed": "the payslip was reversed",
}
#: What the hourly job sends again by itself once it is put right.
_BY_ITSELF = ("address", "off")


@dataclass(frozen=True)
class Choice:
    """Where the next payslip goes, and what to remember."""

    to: str
    stored: str
    pending: str
    #: The address to tell that another one is taking over.
    tell: str = ""


def choose(
    stored: str,
    since: datetime | None,
    pending: str,
    employer: Sequence[tuple[str, datetime]],
    own: Sequence[str],
) -> Choice:
    """``employer``: newest first. ``own``: confirmed by the person, the one
    confirmed longest ago first."""
    if pending and pending in own:
        return Choice(pending, pending, "", tell=stored)
    latest, at = employer[0] if employer else ("", None)
    recorded = latest and latest != stored
    if stored and recorded and since and at and _utc(at) > _utc(since):
        return Choice("", stored, latest, tell=stored)
    if stored and (stored in own or any(stored == a for a, _ in employer)):
        return Choice(stored, stored, "")
    if stored:  # no longer theirs or the employer's
        other = own[0] if own else ""
        return Choice(other, other or stored, "", tell=stored if other else "")
    if latest and latest not in own:  # the first one recorded waits too
        return Choice("", "", latest)
    first = latest or (own[0] if own else "")
    return Choice(first, first, "")


def _utc(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _ours(db: Session, tenant_id: UUID, address: str) -> bool:
    """Of the company's mail domains, where those are said."""
    domain = address.rpartition("@")[2].lower()
    domains = company_mail_domains(db, tenant_id)
    return not domains or any(
        domain == own or domain.endswith(f".{own}") for own in domains
    )


def answered_only(answered: str, employer: Sequence[tuple[str, datetime]]) -> str:
    """Without a sign-in: the recorded address, and only if its link was
    answered."""
    latest = employer[0][0] if employer else ""
    return latest if latest and latest == answered else ""


def _recorded(
    db: Session, tenant_id: UUID, party_id: UUID
) -> list[tuple[str, datetime]]:
    """The employer's record, newest first."""
    person = db.get(Party, party_id)
    if person is None or not person.is_active:
        return []
    return [
        (value, at)
        for value, at in addresses_by_employer(db, tenant_id, party_id)
        if _ours(db, tenant_id, value)
        and not held_by_another_since(db, tenant_id, party_id, value)
    ]


def _choice(db: Session, tenant_id: UUID, employee: PayslipStaff) -> Choice:
    person = db.get(Party, employee.person)
    if person is None or not person.is_active:
        return Choice("", "", "")
    employer = _recorded(db, tenant_id, employee.person)
    own = [
        value
        for value, at in confirmed_addresses(db, tenant_id, employee.person)
        if _ours(db, tenant_id, value)
        and not held_by_another_since(db, tenant_id, employee.person, value)
        # confirmed before they left: the mailbox may have been another's since
        and (
            not employee.returned
            or company_day(db, tenant_id, _utc(at)) >= employee.joined
        )
    ]
    return choose(
        employee.address,
        employee.since,
        employee.waiting,
        employer,
        own,
    )


def _employee(db: Session, tenant_id: UUID, ref: str) -> PayslipStaff | None:
    try:
        person = UUID(ref)
    except ValueError:
        return None
    return payslip_address.read(db, tenant_id, person=person)


def _said(choice: Choice) -> str:
    if choice.to:
        return masked_address(choice.to)
    if choice.pending:
        return "a new address waits for their confirmation: nothing is sent"
    return "no confirmed address: nothing is sent"


def _by_hand(db: Session, tenant_id: UUID, employee: PayslipStaff) -> str:
    return answered_only(
        employee.answered,
        _recorded(db, tenant_id, employee.person),
    )


def _shut_out(db: Session, tenant_id: UUID, employee: PayslipStaff) -> bool:
    """Suspended or held completely: the work mailbox is closed to them, and a
    payslip file never goes to a private address by itself."""
    return employee.person in access_holds.suspended(db, tenant_id)


@dataclass(frozen=True)
class Goes:
    """What today's rules say of one person's payslip file."""

    to: str = ""
    #: Why no file goes to them at all.
    no: str = ""
    #: With a sign-in only: what to remember.
    choice: Choice | None = None


def _goes_now(db: Session, tenant_id: UUID, employee: PayslipStaff | None) -> Goes:
    """Asked when the file is made and again as it leaves."""
    # a leaver's work mailbox is the company's again
    if employee is None or employee.over:
        return Goes(no=_LEFT)
    if _shut_out(db, tenant_id, employee):
        return Goes(no=_SUSPENDED)
    if not signs_in(db, tenant_id, employee.person):
        return Goes(to=_by_hand(db, tenant_id, employee))
    choice = _choice(db, tenant_id, employee)
    return Goes(to=choice.to, choice=choice)


def _say_it_is_there(
    db: Session, tenant_id: UUID, party_id: UUID, slip_id: UUID, now: datetime
) -> None:
    """The date-only word; without it payroll still reads it on the run's page."""
    try:
        with db.begin_nested():
            raise_notice(
                db,
                tenant_id,
                "template_studio.own_money",
                key=f"payslip:{slip_id}",
                values={"day": f"{company_day(db, tenant_id, now):%-d %B}"},
                audiences={"payee": [party_id]},
                now=now,
            )
    except Exception as error:  # one person's word never stops the other payslips
        _LOG.warning("payslip word failed error=%s", type(error).__name__)


def _where(db: Session, tenant_id: UUID, employee: PayslipStaff) -> str:
    if employee.over:
        return "they no longer work here: give it by hand"
    if _shut_out(db, tenant_id, employee):
        return "suspended: give it by hand"
    if signs_in(db, tenant_id, employee.person):
        choice = _choice(db, tenant_id, employee)
        if employee.returned and not choice.to and not choice.pending:
            return "confirm the address again: stop using it, then add it again"
        return _said(choice)
    to = _by_hand(db, tenant_id, employee)
    if to:
        return masked_address(to)
    why = _no_link(db, tenant_id, employee)
    return f"not confirmed: give it by hand{f' ({why})' if why else ''}"


def _held(db: Session, tenant_id: UUID, employee_id: UUID) -> HeldAddress | None:
    employee = payslip_address.read(db, tenant_id, employee_id=employee_id)
    if employee is None or employee.over:
        return None
    recorded = _recorded(db, tenant_id, employee.person)
    return HeldAddress(recorded[0][0], _utc(recorded[0][1])) if recorded else None


def _last_four(db: Session, tenant_id: UUID, employee_id: UUID) -> str | None:
    """Of their own approved salary account: what a stranger who reads the
    mailbox doesn't know."""
    employee = payslip_address.read(db, tenant_id, employee_id=employee_id)
    if employee is None or employee.link_shut:
        return None
    account = db.scalar(
        select(PayAccount).where(
            PayAccount.tenant_id == tenant_id,
            PayAccount.employee_ref == str(employee.person),
            PayAccount.number_approved_at.is_not(None),
        )
    )
    if account is None:
        return None
    try:
        number = open_secret_of(account, "number_secret_sealed") or ""
    except SealedValueError:
        return None
    digits = "".join(c for c in number if c.isdigit())
    return digits[-4:] if len(digits) >= 4 else None


def _links_since(db: Session, tenant_id: UUID, employee_id: UUID) -> list[Any]:
    """The links made for the address as it is recorded now."""
    held = _held(db, tenant_id, employee_id)
    if held is None:
        return []
    # a link is stamped when its transaction began, a moment before the address
    since = held.since - timedelta(minutes=10)
    return [
        link
        for link in links_of(
            db, tenant_id=tenant_id, purpose=_PURPOSE.code, record_id=employee_id
        )
        if _utc(link.created_at) >= since
    ]


def _live(link: Any) -> bool:
    return link.ended_at is None and _utc(link.ends_at) > datetime.now(UTC)


def _base(db: Session, tenant_id: UUID) -> str:
    base = str(resolve(db, FINAL_PAPERS_ADDRESS, tenant_id=tenant_id) or "")
    base = base.strip().rstrip("/")
    return base if base.startswith("https://") else ""


def _no_link(db: Session, tenant_id: UUID, employee: PayslipStaff) -> str:
    """Why no confirmation link is on its way; empty while one is."""
    if _held(db, tenant_id, employee.employee_id) is None:
        return "no work e-mail is recorded"
    if not _base(db, tenant_id):
        return "no link sent: the web address for links is not set"
    if employee.link_shut:
        return "too many wrong tries: the payslip link has to be opened again"
    if _last_four(db, tenant_id, employee.employee_id) is None:
        # not why: not everybody who reads this sees pay
        return "no link could be sent: ask payroll"
    links = _links_since(db, tenant_id, employee.employee_id)
    if any(_live(link) for link in links):
        return ""
    if links:
        return "the link ended: confirm the work e-mail again"
    return "no link sent: confirm the work e-mail again"


def _shown(db: Session, tenant_id: UUID, employee_id: UUID) -> dict | None:
    employee = payslip_address.read(db, tenant_id, employee_id=employee_id)
    if _held(db, tenant_id, employee_id) is None or employee is None:
        return None
    return {"date_of_joining": employee.joined}


def _answered(
    db: Session, tenant_id: UUID, employee_id: UUID, given: Mapping[str, str]
) -> LinkDone:
    held = _held(db, tenant_id, employee_id)
    if held is None:
        raise LinkRefused(_GONE)
    payslip_address.answered(db, tenant_id, employee_id, held.address)
    return LinkDone(_DONE)


_SHUT = NoticeDeclaration(
    code="people_payslip_mail.shut",
    label="A payslip link is shut after wrong tries",
    variables=("name",),
    audiences=("pay_approvers",),
    outside=(),
    sample={"name": "Ada Obi"},
)


_SHUT_TEXT = MessageText(
    _SHUT.code,
    "A payslip link is shut: {name}",
    "The payslip link of {name} is shut after wrong tries. Please check it and "
    "open it again.",
)


def tell_shut(db: Session, tenant_id: UUID, now: datetime) -> None:
    """Whoever approves pay accounts hears of a shut link, once until it is
    opened again."""
    tried = select(AccessLink.record_id).where(
        AccessLink.tenant_id == tenant_id,
        AccessLink.purpose == _PURPOSE.code,
        AccessLink.wrong_total > 0,
    )
    approvers: list[UUID] | None = None
    for employee_id in sorted(set(db.scalars(tried))):
        employee = payslip_address.read(db, tenant_id, employee_id=employee_id)
        if employee is None or employee.over or not employee.link_shut:
            continue
        if approvers is None:
            holders = current_staff(db, tenant_id, code=_APPROVES).subquery()
            approvers = sorted(db.scalars(select(holders.c[0])))
        raise_notice(
            db,
            tenant_id,
            _SHUT.code,
            key=f"{_SHUT.code}:{employee.employee_id}:{employee.forgiven}",
            values={"name": employee.name},
            audiences={"pay_approvers": [a for a in approvers if a != employee.person]},
            now=now,
        )


_TITLE = LocalizedText("people_payslip_mail.address", "Confirm your payslip address")
_GONE = LocalizedText("people_payslip_mail.gone", "This link no longer works")
_DONE = LocalizedText("people_payslip_mail.done", "Confirmed")

_PURPOSE = LinkPurpose(
    code="people_payslip_mail.address",
    title=_TITLE,
    follows=MAIL_PAYSLIPS,
    right="people.employee.change",
    kind="employee",
    fields=("date_of_joining",),
    show=_shown,
    address_of=_held,
    act=LinkAct(LocalizedText("people_payslip_mail.confirm", "Confirm"), _answered),
    fact_of=_last_four,
    fact_always=True,
    fact_words=LocalizedText(
        "people_payslip_mail.digits", "Last four digits of your salary account"
    ),
    days=14,
    address_hours=0,
)


def _ask_to_confirm(
    db: Session,
    tenant_id: UUID,
    employee: PayslipStaff,
    by: UUID,
    now: datetime,
    *,
    by_person: bool = False,
) -> None:
    """The mail holds only the link. By itself one link for a recorded address;
    one that ran out, was taken back or ended by wrong tries is made again only
    when a person records the address."""
    held = _held(db, tenant_id, employee.employee_id)
    base = _base(db, tenant_id)
    if held is None or not base:
        return
    links = _links_since(db, tenant_id, employee.employee_id)
    if any(_live(link) for link in links) or (links and not by_person):
        return
    end_links(
        db, tenant_id=tenant_id, purpose=_PURPOSE.code, record_id=employee.employee_id
    )
    try:
        path = make_link(
            db,
            tenant_id=tenant_id,
            purpose=_PURPOSE.code,
            record_id=employee.employee_id,
            by=by,
        )
    except LinkError:
        return  # the staff record says that no link was sent
    where, _, token = path.partition("#")
    create_dispatch(
        db,
        tenant_id,
        idempotency_key=(
            f"payslip-confirm:{employee.employee_id}:{sha256(token.encode()).hexdigest()[:16]}"
        ),
        on_conflict="return_existing",
        channel="email",
        category="account.access",
        address=held.address,
        subject=_TITLE.default,
        text=(
            "Open this link. You will be asked for a code, sent to this address, "
            "and the last four digits of your salary account.\n"
            f"{base}{where}#{{secret}}\n"
        ),
        secret=token,
        secret_until=now + timedelta(days=_PURPOSE.days),
        template_provenance="people:payslip_mail",
    )


def _held_addresses(
    db: Session, tenant_id: UUID, employee: PayslipStaff, new: str
) -> list[str]:
    """Every address the person has here besides the new one: where payslips
    go, the one answered, the sign-in's, the ones they confirmed and the work
    address recorded before."""
    person = db.get(Party, employee.person)
    before = next(
        (
            value
            for value, _ in addresses_by_employer(
                db, tenant_id, employee.person, ended=True
            )
            if value != new
        ),
        None,
    )
    found = {
        employee.address,
        employee.answered,
        person.email if person else None,
        before,
        *(value for value, _ in confirmed_addresses(db, tenant_id, employee.person)),
    }
    return sorted({a.lower() for a in found if a} - {new.lower()})


def address_recorded(ctx: Any, employee_id: UUID) -> None:
    """The old address is told at once; somebody without a sign-in is asked to
    confirm the new one."""
    db, tenant_id = ctx.db, ctx.tenant_id
    employee = payslip_address.read(db, tenant_id, employee_id=employee_id)
    if employee is None or not resolve(db, MAIL_PAYSLIPS, tenant_id=tenant_id):
        return
    recorded = _recorded(db, tenant_id, employee.person)
    new = recorded[0][0] if recorded else ""
    if not new:
        return
    for old in _held_addresses(db, tenant_id, employee, new):
        _tell_old(db, tenant_id, employee.person, old, new)
    if not signs_in(db, tenant_id, employee.person):
        _ask_to_confirm(
            db, tenant_id, employee, UUID(ctx.actor_id), ctx.now, by_person=True
        )


def _told(db: Session, tenant_id: UUID, party_id: UUID) -> list[tuple[str, str]]:
    """On the staff record."""
    if not resolve(db, MAIL_PAYSLIPS, tenant_id=tenant_id):
        return []
    employee = _employee(db, tenant_id, str(party_id))
    if employee is None:
        return []
    return [("Payslips by e-mail", _where(db, tenant_id, employee))]


def _taken_back(db: Session, tenant_id: UUID, slip_id: UUID) -> dict[str, str]:
    """Message id -> why, of this payslip's messages that did not go."""
    said = db.scalars(
        select(AuditEvent.details)
        .where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.action == _WITHHELD,
            AuditEvent.entity_type == _SLIP,
            AuditEvent.entity_id == str(slip_id),
        )
        .order_by(AuditEvent.occurred_at)
    )
    return {str(d["message"]): str(d["why"]) for d in said if d and "message" in d}


def _key(slip_id: UUID, taken_back: int) -> str:
    """One message for each time the last one was taken back."""
    return f"{_MAIL_KEY}{slip_id}" + (f":{taken_back}" if taken_back else "")


def _withheld(db: Session, tenant_id: UUID, run_id: UUID, ref: str) -> str:
    """Why this run's payslip file was not sent; empty where nothing is held
    back, and once a new message is on its way."""
    slips = db.scalars(
        select(Payslip.id).where(
            Payslip.tenant_id == tenant_id,
            Payslip.run_id == run_id,
            Payslip.employee_ref == ref,
            Payslip.reversed_at.is_(None),
        )
    ).all()
    for slip_id in slips:
        taken = _taken_back(db, tenant_id, slip_id)
        key = _key(slip_id, len(taken))
        if taken and find_dispatch_by_key(db, tenant_id, key) is None:
            return list(taken.values())[-1]
    return ""


def _goes_to(db: Session, tenant_id: UUID, ref: str, run_id: UUID) -> str:
    """For the run's page: where it will go, or why it did not."""
    why = _withheld(db, tenant_id, run_id, ref)
    if why in _BY_ITSELF:
        days = resolve(db, MAIL_DAYS, tenant_id=tenant_id)
        return (
            f"not sent, {_WHY[why]}: it goes by itself when that is put right "
            f"within {days} days of posting, or give it by hand"
        )
    if why in _WHY:
        return f"not sent, {_WHY[why]}: give it by hand"
    if not resolve(db, MAIL_PAYSLIPS, tenant_id=tenant_id):
        return ""
    employee = _employee(db, tenant_id, ref)
    if employee is None:
        return ""
    return _where(db, tenant_id, employee)


def _tell_old(db: Session, tenant_id: UUID, party_id: UUID, old: str, new: str) -> None:
    recorded = _recorded(db, tenant_id, party_id)
    # once for each time it is recorded: back to an earlier one and on again is new
    at = recorded[0][1].isoformat() if recorded and recorded[0][0] == new else ""
    once = sha256(f"{old}|{new}|{at}".encode()).hexdigest()[:32]
    create_dispatch(
        db,
        tenant_id,
        idempotency_key=f"payslip-address:{party_id}:{once}",
        on_conflict="return_existing",
        channel="email",
        category="payroll",
        address=old,
        subject="Your payslips are to go to another address",
        text=(
            "Payslips are to go to another e-mail address than this one. "
            "If you did not expect that, tell the people who pay you.\n"
        ),
        template_provenance="people:payslip_mail",
    )


def _send(
    db: Session, tenant_id: UUID, slip_id: UUID, actor: UUID, to: str, now: datetime
) -> None:
    ctx = SimpleNamespace(db=db, tenant_id=tenant_id, actor_id=str(actor), now=now)
    name, _ = documents.payslip_pdf(ctx, slip_id)
    document = newest_documents(
        db,
        scope=TenantScope(tenant_id),
        record_type=documents.RECORD,
        record_ids=[slip_id],
    ).get(slip_id)
    create_dispatch(
        db,
        tenant_id,
        idempotency_key=_key(slip_id, len(_taken_back(db, tenant_id, slip_id))),
        on_conflict="return_existing",
        channel="email",
        category="payroll",
        address=to,
        subject="Your payslip",
        text="Your payslip is attached.\n",
        attachments=(
            AttachmentRef(ATTACHMENT_KIND, str(document), name, "application/pdf"),
        ),
        template_provenance="people:payslip_mail",
    )


def _not_now(db: Session, tenant_id: UUID, slip: Any, address: str) -> str:
    """Why this waiting file must not go to ``address``; empty while it may."""
    if not resolve(db, MAIL_PAYSLIPS, tenant_id=tenant_id):
        return "off"
    if slip is None or slip.released != "yes" or slip.reversed_at is not None:
        return "reversed"
    goes = _goes_now(db, tenant_id, _employee(db, tenant_id, slip.employee_ref))
    if goes.no == _SUSPENDED:
        raise DeliveryDeferred("suspended", retry_after=3600)
    if goes.no:
        return goes.no
    if not goes.to or goes.to.casefold() != address.casefold():
        return "address"
    return ""


def _held_at_send(db: Session, tenant_id: UUID, dispatch_id: UUID) -> str | None:
    """Asked as a message leaves, also one a person sends again. While its
    person is suspended or held it stays back and is asked again, so that it
    goes after a lift; the date-only word is the hourly job's. Anything else
    that would not make it now withdraws this message for good. One already
    settled is left as it is."""
    message = db.scalar(
        select(CommunicationDispatch).where(
            CommunicationDispatch.tenant_id == tenant_id,
            CommunicationDispatch.dispatch_id == dispatch_id,
        )
    )
    if (
        message is None
        or not message.idempotency_key.startswith(_MAIL_KEY)
        # a line for one already sent would send it twice
        or message.status != DISPATCH_PENDING
    ):
        return None
    slip_id = UUID(message.idempotency_key.removeprefix(_MAIL_KEY).partition(":")[0])
    slip = db.scalar(
        select(Payslip).where(Payslip.tenant_id == tenant_id, Payslip.id == slip_id)
    )
    why = _not_now(db, tenant_id, slip, message.address or "")
    if not why:
        return None
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="service",
        actor_id="payroll",
        action=_WITHHELD,
        entity_type=_SLIP,
        entity_id=str(slip_id),
        details={"why": why, "message": str(dispatch_id)},
    )
    return _WHY[why]


register_send_check(_held_at_send)


def mail_payslips(db: Session, tenant_id: UUID, now: datetime) -> None:
    """Each posted payslip once; the same key keeps a second run from sending."""
    if not resolve(db, MAIL_PAYSLIPS, tenant_id=tenant_id):
        return
    rows = db.execute(
        select(Payslip.id, Payslip.employee_ref, PayrollRun.finalized_by_id)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
        .where(
            Payslip.tenant_id == tenant_id,
            Payslip.released == "yes",
            Payslip.reversed_at.is_(None),
            # composing this never sends history
            PayrollRun.finalized_at
            >= now - timedelta(days=int(resolve(db, MAIL_DAYS, tenant_id=tenant_id))),
        )
    ).all()
    for slip_id, ref, actor in rows:
        employee = _employee(db, tenant_id, ref)
        goes = _goes_now(db, tenant_id, employee)
        if employee is None or goes.no == _LEFT:
            continue
        if goes.no:
            _say_it_is_there(db, tenant_id, employee.person, slip_id, now)
            continue
        choice = goes.choice
        if choice is None:  # no sign-in
            to = goes.to
            if actor is None:
                continue
            if not to:
                _ask_to_confirm(db, tenant_id, employee, actor, now)
                continue
            payslip_address.write(db, tenant_id, employee.employee_id, address=to)
            try:
                _send(db, tenant_id, slip_id, actor, to, now)
            except pay.Refused:
                _LOG.warning("payslip %s could not be issued", slip_id)
                return
            continue
        moved = bool(choice.stored) and choice.stored != employee.address
        payslip_address.write(
            db,
            tenant_id,
            employee.employee_id,
            address=choice.stored if moved else None,
            since=now if moved else None,
            waiting=choice.pending,
        )
        if choice.tell and (other := choice.pending or choice.to):
            _tell_old(db, tenant_id, employee.person, choice.tell, other)
        if not choice.to or actor is None:
            continue
        try:
            _send(db, tenant_id, slip_id, actor, choice.to, now)
        except pay.Refused:
            # no file store: the others would fail the same way
            _LOG.warning("payslip %s could not be issued", slip_id)
            return


_PAGE = LocalizedText("people_payslip_mail.settings", "Payslip address confirmation")

module = ModuleManifest(
    code="people_payslip_mail",
    version="0.1.0",
    dependencies=(
        "people",
        "payroll",
        "payroll_documents",
        "document_rendering",
        "party",
    ),
    works_with=("template_studio",),
    link_purposes=(_PURPOSE,),
    audit_actions=(_WITHHELD,),
    words=(_PAGE, *audit_words({_WITHHELD: "Payslip not sent by e-mail"})),
    settings_pages=(
        SettingsPageSpec(
            code="people_payslip_mail.link",
            title=_PAGE,
            group="people",
            fields=tuple(
                SettingsField("auth", spec.key, "number", section="link")
                for spec in _PURPOSE.settings()
            ),
            sections=(SettingsSection("link", _PAGE),),
            read="people.final_papers.change",
            manage="people.final_papers.change",
        ),
    ),
    contributions=(
        Contribution(
            ADDRESS_RECORDED, AddressRecorded("payslip_mail", address_recorded)
        ),
        Contribution(HOURLY_WORK, HourlyWork("payslip_mail", mail_payslips)),
        Contribution(HOURLY_WORK, HourlyWork("payslip_link_shut", tell_shut)),
        Contribution(NOTICE_DECLARATIONS_POINT, _SHUT),
        Contribution(MESSAGE_TEXTS_POINT, _SHUT_TEXT),
        Contribution(PAYSLIP_ROADS, PayslipRoad("mail", _goes_to)),
        Contribution(
            DETAILS_MISSING,
            DetailsMissing("payslip_mail", lambda ctx, party: [], told=_told),
        ),
    ),
)

__all__ = ["mail_payslips", "module"]
