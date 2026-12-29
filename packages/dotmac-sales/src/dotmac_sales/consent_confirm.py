"""A yes typed on a form that doesn't count yet is confirmed by the owner of the
address: one message with a link, and a press on the page it opens. Opening is
not enough, since mail scanners open links.

The message goes by the notices road (`SENDER`, given in ``papers``), so nothing
goes out while the message, its channel or the app's address isn't set up, and
then nothing counts as asked. The link is
the kernel's, without a code: it shows the day only and nobody's name.
An earlier "no" is never asked about and never lifted. Part of the sales with
papers.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.access_links import (
    LinkAct,
    LinkDone,
    LinkError,
    LinkPurpose,
    LinkRefused,
    end_links,
    make_link,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.page_addresses import outside_address
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import address_asked, agreed_to_marketing, say_yes
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_sales.definitions import in_use_on
from dotmac_sales.intake import YesNotAsked, normalised, said_no
from dotmac_sales.models import Lead, LeadEnquiry
from dotmac_sales.settings import ASK_TO_CONFIRM_YES, YES_ASK_DAYS, YES_ASKS_A_DAY

__all__ = [
    "PURPOSES",
    "SENDER",
    "Sender",
    "ask",
    "ask_waiting",
    "ask_waiting_job",
    "still_asked",
    "text",
]

_log = logging.getLogger(__name__)
_PER_RUN: Final = 500


def _number_asked(row: LeadEnquiry) -> list[str]:
    return [c for c in (row.yes_asked_channel or "").split(",") if c]


def _asked_at(
    db: Session, tenant_id: UUID, enquiry_id: UUID, channel: str
) -> tuple[LeadEnquiry, str] | None:
    """The enquiry and the address asked on this channel, while it still stands
    on the lead's person, its yes still doesn't count and nobody said no from
    it."""
    row = db.get(LeadEnquiry, enquiry_id)
    if row is None or row.tenant_id != tenant_id:
        return None
    if channel == "email":
        address = row.yes_asked_email
    elif channel in _number_asked(row) or (
        channel == "phone" and not row.yes_asked_channel
    ):
        address = row.yes_asked_phone
    else:
        return None
    lead = db.get(Lead, row.lead_id)
    if (
        not address
        or lead is None
        or not in_use_on(db, tenant_id, lead.party_id, channel, address)
        or said_no(db, tenant_id, [(channel, address)])
        or agreed_to_marketing(db, tenant_id, channel, address)
    ):
        return None
    return row, address


def still_asked(
    db: Session, tenant_id: UUID, enquiry_id: UUID, channel: str
) -> str | None:
    """The address to send to, while it is still to be confirmed."""
    found = _asked_at(db, tenant_id, enquiry_id, channel)
    return None if found is None else found[1]


def text(by: str) -> str:
    """The message asking; it names the day and the channel, never a name."""
    return (
        "On {day} this was typed into a form of ours, with a yes to our offers "
        f"by {by}. If that was you, confirm it here: {{link}}\n"
        "If it was not you, do nothing: you will get no offers from it."
    )


def _purpose(channel: str, title: str, press: str) -> LinkPurpose:
    code = f"sales.confirm_yes_{channel}"

    def show(
        db: Session, tenant_id: UUID, enquiry_id: UUID
    ) -> Mapping[str, Any] | None:
        found = _asked_at(db, tenant_id, enquiry_id, channel)
        return (
            None
            if found is None
            else {
                "received_at": company_day(
                    db, tenant_id, found[0].received_at
                ).isoformat()
            }
        )

    def confirm(
        db: Session, tenant_id: UUID, enquiry_id: UUID, _given: Mapping[str, str]
    ) -> LinkDone:
        found = _asked_at(db, tenant_id, enquiry_id, channel)
        lead = None if found is None else db.get(Lead, found[0].lead_id)
        if lead is not None:
            say_yes(
                db,
                scope=TenantScope(tenant_id),
                party_id=lead.party_id,
                channel=channel,
                value=found[1],
                source=f"confirmed-link:{enquiry_id}",
                at=datetime.now(UTC),
                shown=True,
            )
        # a "no" said meanwhile writes nothing
        if lead is None or not agreed_to_marketing(db, tenant_id, channel, found[1]):
            raise LinkRefused(T("sales.confirm_yes.gone", "This can't be confirmed."))
        end_links(db, tenant_id=tenant_id, purpose=code, record_id=enquiry_id)
        return LinkDone(T("sales.confirm_yes.done", "Thank you. Your yes is noted."))

    return LinkPurpose(
        code=code,
        title=T(f"{code}.title", title),
        right="sales.lead.change",
        kind="lead_enquiry",
        fields=("received_at",),
        show=show,
        code_asked=False,
        act=LinkAct(T(f"{code}.press", press), confirm),
        days=7,
    )


PURPOSES: Final = (
    _purpose("email", "Confirm your yes by e-mail", "Yes, send me offers by e-mail"),
    # the one tick, where no channel was named
    _purpose(
        "phone",
        "Confirm your yes by text message",
        "Yes, send me offers by text message",
    ),
    _purpose(
        "sms",
        "Confirm your yes by text message",
        "Yes, send me offers by text message",
    ),
    _purpose(
        "whatsapp",
        "Confirm your yes by WhatsApp",
        "Yes, send me offers by WhatsApp",
    ),
)


class Sender(Protocol):
    """The notices road, given by the composition that has it."""

    def send(
        self,
        db: Session,
        tenant_id: UUID,
        channel: str,
        enquiry_id: UUID,
        link: str,
    ) -> int: ...


SENDER: Final[list[Sender]] = []


class _NotSent(Exception):
    pass


def ask(
    db: Session,
    tenant_id: UUID,
    enquiry_id: UUID,
    unconfirmed: list[tuple[str, str]],
    *,
    may: bool = True,
) -> bool:
    """One message to each address not asked within the days set, where the
    company has switched the asking on. ``may``: false where this visitor has
    had their number; nothing is sent then or later. False: the day's number is
    used up, and what is left waits on the enquiry."""
    if not SENDER or not resolve(db, ASK_TO_CONFIRM_YES, tenant_id=tenant_id):
        return True
    now = datetime.now(UTC)
    row = db.get(LeadEnquiry, enquiry_id)
    if not may:
        row.yes_not_asked = YesNotAsked.VISITOR_LIMIT.value
        db.flush()
        return True
    waited, waiting, full = bool(row.yes_waiting), [], False
    most = int(resolve(db, YES_ASKS_A_DAY, tenant_id=tenant_id))
    # forms at once: each waits for the one before, and sees what it asked
    db.execute(
        select(func.pg_advisory_xact_lock(func.hashtext(f"sales.yes_ask:{tenant_id}")))
    )
    # one no longer in use on the lead's person is neither counted nor kept
    # waiting; the lead says why
    lead = db.get(Lead, row.lead_id)
    unconfirmed = [
        (channel, address)
        for channel, address in unconfirmed
        if lead is not None
        and in_use_on(db, tenant_id, lead.party_id, channel, address)
    ]
    for position, (channel, address) in enumerate(unconfirmed):
        if agreed_to_marketing(db, tenant_id, channel, address):
            continue
        numbers = LeadEnquiry.yes_asked_channel
        asked = db.scalar(
            select(
                func.count(LeadEnquiry.yes_asked_email)
                + func.count(LeadEnquiry.yes_asked_phone)
                # one message for each channel the number was asked about
                + func.coalesce(
                    func.sum(
                        func.length(numbers)
                        - func.length(func.replace(numbers, ",", ""))
                    ),
                    0,
                )
            ).where(
                LeadEnquiry.tenant_id == tenant_id,
                LeadEnquiry.yes_asked_at > now - timedelta(days=1),
            )
        )
        if (asked or 0) >= most:
            _log.warning(
                "sales: the day's %s messages to confirm a yes are used up "
                "(enquiry %s not asked)",
                most,
                enquiry_id,
            )
            waiting += [one for one, _ in unconfirmed[position:]]
            full = True
            break
        try:
            # nothing is kept as asked unless a message is on its way
            with db.begin_nested():
                # one count with every other road that asks an address
                if not address_asked(db, tenant_id, channel, address, now=now):
                    continue
                if channel == "email":
                    row.yes_asked_email = address
                else:
                    row.yes_asked_phone = address
                    row.yes_asked_channel = ",".join(
                        dict.fromkeys([*_number_asked(row), channel])
                    )
                row.yes_asked_at = now
                db.flush()
                path = make_link(
                    db,
                    tenant_id=tenant_id,
                    purpose=f"sales.confirm_yes_{channel}",
                    record_id=enquiry_id,
                    by=None,
                )
                link = outside_address(db, tenant_id, path)
                if not link.startswith("http") or not SENDER[0].send(
                    db, tenant_id, channel, enquiry_id, link
                ):
                    raise _NotSent
        except (_NotSent, LinkError):
            # one that waited keeps waiting until it can be sent
            if waited:
                waiting.append(channel)
            continue
    row.yes_waiting = ",".join(waiting) or None
    row.yes_not_asked = YesNotAsked.DAY_LIMIT.value if waiting else None
    db.flush()
    return not full


def ask_waiting(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Those the day's number left out, oldest first, while their entry is
    recent enough. Returns how many were gone through."""
    if not SENDER or not resolve(db, ASK_TO_CONFIRM_YES, tenant_id=tenant_id):
        return 0
    since = now - timedelta(days=int(resolve(db, YES_ASK_DAYS, tenant_id=tenant_id)))
    gone = 0
    for row in db.scalars(
        select(LeadEnquiry)
        .where(
            LeadEnquiry.tenant_id == tenant_id,
            LeadEnquiry.yes_waiting.is_not(None),
            LeadEnquiry.received_at > since,
        )
        .order_by(LeadEnquiry.received_at, LeadEnquiry.id)
        .limit(_PER_RUN)
        .with_for_update(skip_locked=True)
    ).all():
        reach = [
            (channel, normalised(channel, typed))
            for channel in str(row.yes_waiting).split(",")
            if (typed := row.email if channel == "email" else row.phone)
        ]
        refused = said_no(db, tenant_id, reach)  # said since they wrote
        gone += 1
        left = [one for one in reach if one[1] not in refused]
        if not ask(db, tenant_id, row.id, left):
            break
    return gone


def ask_waiting_job(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        gone = ask_waiting(db, tenant_id, datetime.now(UTC))
    return JobOutcome(counters={"asked_later": gone})
