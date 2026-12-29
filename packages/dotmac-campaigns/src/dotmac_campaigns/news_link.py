"""The news sign-up joined to a public form, the page of its link and the
message. Composed only where campaigns, forms and the links without an account
are all there; off until the company switches it on. It holds no tables."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_forms.openings import HAND_IN_POINT, PublicHandIn
from dotmac_forms.service import forget_answers
from dotmac_kernel.access_links import LinkPurpose
from dotmac_kernel.contributions import Contribution, link_on
from dotmac_kernel.jobs import JobOutcome, JobSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.page_addresses import app_address
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import PartyInvariantError, normalised
from dotmac_template_studio import (
    NOTICE_POINT,
    RECIPIENT_POINT,
    NoticeType,
    RecipientSource,
    raise_notice,
)
from sqlalchemy.orm import Session

from dotmac_campaigns import news
from dotmac_campaigns.marketing_models import NEWS_CHANGE
from dotmac_campaigns.settings import (
    NEWS_ASKS_A_VISITOR,
    NEWS_KEEP_DAYS,
    NEWS_SIGNUP,
)

CODE: Final = "campaigns_forms"
_SOURCE: Final = "campaigns.news_signup"


def _still(db: Session, tenant_id: UUID, key: str) -> str | None:
    """Asked just before sending: a "no" said since, or switched off."""
    signup_id = UUID(key.rpartition(":")[2])
    if not link_on(db, tenant_id, CODE):
        return "switched_off"
    return None if news.open_one(db, tenant_id, signup_id) else "no_longer_asked"


NOTICE: Final = NoticeType(
    code=f"{CODE}.news_confirm",
    label="Confirm a news sign-up",
    variables=("link",),
    audiences=("recipient",),
    outside=("recipient",),
    channels=("email",),
    sample={"link": "https://example.test/link/show#1"},
    must_check=True,
    still_valid=_still,
)


def _address(
    db: Session, tenant_id: UUID, signup_id: UUID, slot: str, channel: str
) -> str | None:
    if slot != "email" or channel != "email":
        return None
    row = news.open_one(db, tenant_id, signup_id)
    return None if row is None else row.email


def _send(db: Session, tenant_id: UUID, signup_id: UUID, link: str) -> int:
    return raise_notice(
        db,
        tenant_id,
        NOTICE,
        key=f"{NOTICE.code}:{signup_id}",
        values={"link": link},
        addresses=((_SOURCE, signup_id, "email"),),
    )


def _take(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    submission_id: UUID,
    form_name: str,
    answers: Mapping[str, str],
    consent: str,
    received_at: datetime,
    may_message: bool | None = None,
) -> None:
    if not link_on(db, tenant_id, CODE):
        return
    news.hear(
        db,
        tenant_id,
        signup_id=submission_id,
        email=answers.get("email", ""),
        name=answers.get("name", ""),
        consent_text=consent,
        may=bool(may_message),
    )


def _refuses(answers: Mapping[str, str]) -> str:
    """By the shape of what was typed only: never by what is known."""
    try:
        normalised("email", answers.get("email", ""))
    except PartyInvariantError:
        return "Check the e-mail address."
    return ""


def _ready(db: Session, tenant_id: UUID) -> str:
    if not link_on(db, tenant_id, CODE):
        return "News sign-up is switched off in Campaigns' settings."
    if not app_address(db, tenant_id):
        return "Set the application's address first."
    return ""


def _a_visitor(db: Session, tenant_id: UUID) -> int:
    return int(resolve(db, NEWS_ASKS_A_VISITOR, tenant_id=tenant_id))


HAND_IN: Final = PublicHandIn(
    "news",
    "A news sign-up",
    _take,
    messages_a_day=_a_visitor,
    messages_unticked=True,
    needs=(("email",),),
    needs_said="A news sign-up form asks for an e-mail address (question 'email').",
    refuses=_refuses,
    ready=_ready,
)


def _no_longer_than_kept(db: Any, tenant_id: Any, value: object) -> None:
    kept = int(resolve(db, NEWS_KEEP_DAYS, tenant_id=tenant_id))
    if int(str(value)) > kept:
        raise ValueError(
            f"a sign-up nobody confirmed is kept {kept} days: the link can't last "
            "longer"
        )


PURPOSE: Final = LinkPurpose(
    code=news.PURPOSE,
    title=T("campaigns.news.title", "Confirm your sign-up"),
    right=NEWS_CHANGE,
    kind="news_signup",
    fields=("words", "asked_at"),
    show=news.show,
    code_asked=False,
    act=news.CONFIRM,
    other=news.NOT_ME,
    follows=NEWS_SIGNUP,
    days=30,
    lasts_check=_no_longer_than_kept,
)


_LINK_PAGE: Final = SettingsPageSpec(
    code="campaigns_forms.link",
    title=T("campaigns.news.settings", "News sign-up link"),
    group="campaigns",
    fields=tuple(
        SettingsField("auth", spec.key, "number", section="link")
        for spec in PURPOSE.settings()
    ),
    sections=(SettingsSection("link", T("campaigns.news.settings_link", "Link")),),
    search=("news", "link"),
    read=NEWS_CHANGE,
    manage=NEWS_CHANGE,
)


def ask_waiting_job(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        gone = news.ask_waiting(db, tenant_id, _send)
    return JobOutcome(counters={"asked_later": gone})


def forget(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Sign-ups nobody confirmed go after the days set, and with each the form's
    copy of what was typed. The link ends by itself and holds no address; a
    confirmed one stays as the proof."""
    rows = news.expired(db, tenant_id, now)
    for row in rows:
        forget_answers(db, tenant_id=tenant_id, submission_id=row.id)
        db.delete(row)
    db.flush()
    return len(rows)


def forget_job(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        gone = forget(db, tenant_id, datetime.now(UTC))
    return JobOutcome(counters={"forgotten": gone})


module: Final = ModuleManifest(
    # written out: the edge rule reads a link's code from the text
    code="campaigns_forms",
    version="0.1.0",
    joins=("campaigns", "forms", "access_link", "template_studio"),
    effects=("sends_outside",),
    switch=NEWS_SIGNUP,
    job_package="dotmac_campaigns",
    link_purposes=(PURPOSE,),
    settings_pages=(_LINK_PAGE,),
    jobs=(
        JobSpec(
            code="campaigns_forms.ask_waiting",
            handler="dotmac_campaigns.news_link:ask_waiting_job",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            mode="own_session",
            held_because="a message not yet asked for waits until it is on again",
        ),
        JobSpec(
            code="campaigns_forms.forget",
            handler="dotmac_campaigns.news_link:forget_job",
            plane=ModulePlane.TENANT,
            interval_seconds=86400,
            mode="own_session",
            even_off=True,
        ),
    ),
    contributions=(
        Contribution(HAND_IN_POINT, HAND_IN),
        Contribution(NOTICE_POINT, NOTICE),
        Contribution(
            MESSAGE_TEXTS_POINT,
            MessageText(NOTICE.code, "Please confirm your sign-up", news.TEXT),
        ),
        Contribution(RECIPIENT_POINT, RecipientSource(_SOURCE, address=_address)),
    ),
)

__all__ = ["CODE", "HAND_IN", "NOTICE", "PURPOSE", "module"]
