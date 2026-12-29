"""News sign-up: somebody types an address into a public form, one message with a
link goes to it, and only a press on the page it opens is a yes to our offers.

A "no" or the stop list wins, looked at when asked, when the message leaves and
at the press. The message holds fixed words only, nothing the visitor typed. The
press is a yes to offers and nothing else: it confirms no address for signing
in, a new password, a payslip or a contract. What the form page shows is the
same whoever writes; what became of a sign-up is read by staff only.

The form, the link and the message are joined in ``news_link``.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import NAMESPACE_URL, UUID, uuid5

from dotmac_kernel.access_links import (
    LinkAct,
    LinkDone,
    LinkError,
    LinkRefused,
    end_links,
    make_link,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.consent import suppress, suppression_reason
from dotmac_kernel.consent_models import REASON_UNSUBSCRIBE, SCOPE_MARKETING
from dotmac_kernel.display import company_day
from dotmac_kernel.page_addresses import outside_address
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import (
    ADDRESS_ASK_DAYS,
    address_asked,
    normalised,
    receives_offers,
    refused_marketing,
    yes_for_offers,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_campaigns.marketing_models import NewsOutcome, NewsSignup
from dotmac_campaigns.service import CAMPAIGN_CATEGORY
from dotmac_campaigns.settings import NEWS_ASKS_A_DAY, NEWS_KEEP_DAYS

PURPOSE: Final = "campaigns_forms.news"
#: Shown on the page of the link, and kept with the sign-up.
WORDS: Final = (
    "A yes here is for all our offers by e-mail, not only news. Every one of "
    "them has a link that stops them. If you stopped our e-mails before, write "
    "to us instead."
)
TEXT: Final = (
    "This address was typed into our news sign-up. If that was you, confirm it "
    "here: {link}\n"
    "If it was not you, do nothing and we send you no offers, or say so on that "
    "page and we won't ask again."
)
_ACTOR: Final = uuid5(NAMESPACE_URL, "campaigns:news-signup")
_PER_RUN: Final = 500
_IN_A_NAME: Final = frozenset(" -'\u2019")

#: ``(db, tenant_id, signup_id, link) -> messages made``; given by the joining.
Send = Callable[[Session, UUID, UUID, str], int]


class _NotSent(Exception):
    pass


def _refused(db: Session, tenant_id: UUID, email: str) -> bool:
    """A "no" from the holder, or the address on the stop list."""
    stopped = suppression_reason(
        db, tenant_id, channel="email", address=email, category=CAMPAIGN_CATEGORY
    )
    return stopped is not None or refused_marketing(db, tenant_id, "email", email)


def _a_name(typed: str) -> str:
    """The name a stranger typed, only where it reads as a name: letters, spaces,
    hyphens and apostrophes. Anything else is no name, so no offer greets the
    holder with an insult or a web address."""
    name = typed.strip()
    fine = all(c in _IN_A_NAME or unicodedata.category(c)[0] in "LM" for c in name)
    return name if fine else ""


def _not_asked(db: Session, row: NewsSignup, why: str) -> None:
    row.outcome, row.why = NewsOutcome.NOT_ASKED, why
    db.flush()


def ask(db: Session, tenant_id: UUID, row: NewsSignup, send: Send) -> bool:
    """One message for this sign-up, or why not. False: the day's number is used
    up, and it waits."""
    now = datetime.now(UTC)
    if _refused(db, tenant_id, row.email):
        _not_asked(db, row, "said_no")
        return True
    if receives_offers(db, tenant_id, "email", row.email):
        _not_asked(db, row, "already")
        return True
    # forms at once: each waits for the one before, and sees what it asked
    db.execute(
        select(func.pg_advisory_xact_lock(func.hashtext(f"campaigns.news:{tenant_id}")))
    )
    most = int(resolve(db, NEWS_ASKS_A_DAY, tenant_id=tenant_id))
    today = db.scalar(
        select(func.count(NewsSignup.id)).where(
            NewsSignup.tenant_id == tenant_id,
            NewsSignup.asked_at > now - timedelta(days=1),
        )
    )
    if (today or 0) >= most:
        row.outcome, row.why = NewsOutcome.WAITING, "day_limit"
        db.flush()
        return False
    try:
        # nothing is kept as asked unless a message is on its way
        with db.begin_nested():
            # one count with every other road that asks an address
            if not address_asked(db, tenant_id, "email", row.email, now=now):
                # maybe asked because a stranger typed it: this one waits its
                # turn, so nobody's own sign-up is lost
                row.outcome, row.why = NewsOutcome.WAITING, "lately"
                db.flush()
                return True
            row.outcome, row.why, row.asked_at = NewsOutcome.ASKED, "", now
            db.flush()
            path = make_link(
                db, tenant_id=tenant_id, purpose=PURPOSE, record_id=row.id, by=None
            )
            link = outside_address(db, tenant_id, path)
            if not link.startswith("http") or not send(db, tenant_id, row.id, link):
                raise _NotSent
    except (_NotSent, LinkError):
        row.outcome, row.why, row.asked_at = NewsOutcome.WAITING, "not_sent", None
        db.flush()
    return True


def hear(
    db: Session,
    tenant_id: UUID,
    *,
    signup_id: UUID,
    email: str,
    name: str,
    consent_text: str,
    may: bool,
) -> None:
    """What the public form hands in: it is only kept, and the job asks. How long
    the page takes says nothing about the address. The same hand-in twice is kept
    once. ``may``: false where this visitor has had their number for the day."""
    if db.get(NewsSignup, signup_id) is not None:
        return
    row = NewsSignup(
        id=signup_id,
        tenant_id=tenant_id,
        email=normalised("email", email),
        name=name.strip()[:120],
        outcome=NewsOutcome.WAITING,
        why="",
        words=WORDS,
        consent_text=consent_text[:2000],
    )
    db.add(row)
    db.flush()
    if not may:
        _not_asked(db, row, "visitor_limit")


def ask_waiting(db: Session, tenant_id: UUID, send: Send) -> int:
    """Those waiting, new ones and those left over, oldest first. Returns how many
    were gone through."""
    gone = 0
    for row in db.scalars(
        select(NewsSignup)
        .where(
            NewsSignup.tenant_id == tenant_id,
            NewsSignup.outcome == NewsOutcome.WAITING,
        )
        # those waiting for their days never stand before the others
        .order_by(NewsSignup.why == "lately", NewsSignup.created_at, NewsSignup.id)
        .limit(_PER_RUN)
        .with_for_update(skip_locked=True)
    ).all():
        gone += 1
        if not ask(db, tenant_id, row, send):
            break
    return gone


def open_one(db: Session, tenant_id: UUID, signup_id: UUID) -> NewsSignup | None:
    """The sign-up while its press is still to come and nobody has said no."""
    row = db.get(NewsSignup, signup_id)
    if (
        row is None
        or row.tenant_id != tenant_id
        or row.outcome != NewsOutcome.ASKED
        or _refused(db, tenant_id, row.email)
    ):
        return None
    return row


def _held(db: Session, tenant_id: UUID, signup_id: UUID) -> NewsSignup:
    # two presses at once: the second waits and finds it answered
    db.get(NewsSignup, signup_id, with_for_update=True, populate_existing=True)
    row = open_one(db, tenant_id, signup_id)
    if row is None:
        raise LinkRefused(T("campaigns.news.gone", "This can't be confirmed."))
    return row


def show(db: Session, tenant_id: UUID, signup_id: UUID) -> Mapping[str, Any] | None:
    row = open_one(db, tenant_id, signup_id)
    if row is None or row.asked_at is None:
        return None
    return {
        "words": row.words,
        "asked_at": f"{company_day(db, tenant_id, row.asked_at):%Y-%m-%d}",
    }


def _confirm(
    db: Session, tenant_id: UUID, signup_id: UUID, _given: Mapping[str, str]
) -> LinkDone:
    row = _held(db, tenant_id, signup_id)
    now = datetime.now(UTC)
    found = yes_for_offers(
        db,
        scope=TenantScope(tenant_id),
        actor=_ACTOR,
        channel="email",
        value=row.email,
        name=_a_name(row.name),
        source=f"news-signup:{row.id}",
        at=now,
    )
    if found is None:
        raise LinkRefused(T("campaigns.news.gone", "This can't be confirmed."))
    party_id, new = found
    row.outcome, row.confirmed_at = NewsOutcome.CONFIRMED, now
    row.party_id, row.new_party_id = party_id, party_id if new else None
    db.flush()
    end_links(db, tenant_id=tenant_id, purpose=PURPOSE, record_id=signup_id)
    return LinkDone(T("campaigns.news.done", "Thank you. You are signed up."))


def _not_me(
    db: Session, tenant_id: UUID, signup_id: UUID, _given: Mapping[str, str]
) -> LinkDone:
    row = _held(db, tenant_id, signup_id)
    suppress(
        db,
        tenant_id,
        channel="email",
        address=row.email,
        scope=SCOPE_MARKETING,
        reason=REASON_UNSUBSCRIBE,
        note="news sign-up: this wasn't me",
    )
    row.outcome = NewsOutcome.NOT_ME
    db.flush()
    end_links(db, tenant_id=tenant_id, purpose=PURPOSE, record_id=signup_id)
    return LinkDone(T("campaigns.news.stopped", "We won't ask this address again."))


CONFIRM: Final = LinkAct(
    T("campaigns.news.press", "Yes, send me your offers"), _confirm
)
NOT_ME: Final = LinkAct(
    T("campaigns.news.not_me", "This wasn't me, don't ask again"), _not_me
)


def expired(db: Session, tenant_id: UUID, now: datetime) -> list[NewsSignup]:
    """Sign-ups nobody confirmed, older than the days set: counted from the
    message where one was sent, so its link never dies before its days."""
    # one more than the days an address is left in peace, or a sign-up waiting
    # for them would be gone before its turn
    days = max(
        int(resolve(db, NEWS_KEEP_DAYS, tenant_id=tenant_id)),
        int(resolve(db, ADDRESS_ASK_DAYS, tenant_id=tenant_id)) + 1,
    )
    return list(
        db.scalars(
            select(NewsSignup)
            .where(
                NewsSignup.tenant_id == tenant_id,
                NewsSignup.outcome != NewsOutcome.CONFIRMED,
                func.coalesce(NewsSignup.asked_at, NewsSignup.created_at)
                < now - timedelta(days=days),
            )
            .limit(_PER_RUN)
            .with_for_update(skip_locked=True)
        )
    )
