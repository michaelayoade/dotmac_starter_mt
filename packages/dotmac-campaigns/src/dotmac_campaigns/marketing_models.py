"""The campaign: the one thing mailings, adverts, posts, leads and figures
belong to. A mailing (``campaigns.campaign``, the stored name it always had)
may be part of one, or stand alone.

The budget is a plan: it is shown and never booked."""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    action,
    amount,
    choice,
    currency,
    day,
    kept,
    kind,
    lets_go,
    link,
    link_outside,
    moment,
    none,
    removed_only,
    restricted,
    steps,
    text,
    whole,
)
from dotmac_kernel.namespaces import module_schema
from dotmac_kernel.party_held import moves, says
from dotmac_kernel.prerequisites import PARTY_PERSON_CATALOG_V1
from dotmac_party import models as _party  # noqa: F401  (declares kind "party")
from sqlalchemy.orm import Mapped

__all__ = [
    "CHANGE",
    "MONEY",
    "NEWS_CHANGE",
    "NEWS_READ",
    "READ",
    "CampaignAdvert",
    "CampaignMember",
    "MarketingCampaign",
    "MarketingStatus",
    "MatchedHow",
    "NewsOutcome",
    "NewsSignup",
]

SCHEMA = module_schema("campaigns")
READ = "campaigns.marketing_campaign.read"
CHANGE = "campaigns.marketing_campaign.change"
#: Budgets, spend and money results; without it a reader sees counts only.
MONEY = "campaigns.marketing_campaign.money"

_GIVEN = Use.LIST | Use.PAGE | Use.FILE | Use.API | Use.CREATE | Use.CHANGE
_SEEN = Use.LIST | Use.PAGE | Use.FILE | Use.API


class MarketingStatus(enum.StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class MatchedHow(enum.StrEnum):
    BY_HAND = "by_hand"
    BY_CODE = "by_code"


def _person(label: str, uses: Use) -> object:
    return link_outside(
        "kernel",
        "party",
        label,
        prerequisite=PARTY_PERSON_CATALOG_V1.name,
        uses=uses,
    )


def _step(
    code: str, label: str, start: tuple[str, ...], to: str, **more: object
) -> object:
    return action(code, label, right=CHANGE, from_states=start, to=to, **more)


class MarketingCampaign(Record):
    __tablename__ = "marketing_campaigns"
    __kind__ = kind(
        "marketing_campaign",
        "Campaign",
        read=READ,
        change=CHANGE,
        sees=EVERYONE_WITH_THE_RIGHT,
        lifecycle=steps(
            "status",
            start="draft",
            running=("active", "paused"),
            # a running campaign is steered; a finished one is fixed
            open={"*": ("active", "paused")},
            actions=(
                _step("start", "Start", ("draft",), "active", undone_by="hold"),
                lets_go(
                    _step(
                        "hold",
                        "Put on hold",
                        ("active",),
                        "paused",
                        undone_by="resume",
                    )
                ),
                _step(
                    "resume",
                    "Resume",
                    ("paused",),
                    "active",
                    undone_by="hold",
                ),
                _step(
                    "finish",
                    "Finish",
                    ("active", "paused"),
                    "completed",
                    undone_by="can't be undone, because a finished campaign is final",
                ),
                lets_go(
                    _step(
                        "cancel",
                        "Cancel",
                        ("draft", "active", "paused"),
                        "cancelled",
                        reason=True,
                        undone_by="can't be undone, because a cancelled campaign is final",
                    )
                ),
            ),
        ),
        ends=kept("enquiries, links and money are counted against it"),
    )
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "code", name="uq_marketing_campaigns_code"),
        sa.CheckConstraint(
            "ends_on IS NULL OR starts_on IS NULL OR ends_on >= starts_on",
            name="ck_marketing_campaigns_dates",
        ),
        {"schema": SCHEMA},
    )

    name: Mapped[str] = text("Name", 200, uses=_GIVEN | Use.SEARCH)
    #: What links, public forms and advert names carry. No personal data.
    code: Mapped[str] = text(
        "Link code", 40, uses=_SEEN | Use.CREATE | Use.SEARCH, fixed=True
    )
    goal: Mapped[str | None] = text("Goal", 500, uses=_GIVEN)
    target_number: Mapped[int | None] = whole("Target number", minimum=0, uses=_GIVEN)
    budget_currency: Mapped[str | None] = currency("Currency", uses=_GIVEN)
    budget_amount: Mapped[Decimal | None] = restricted(
        amount("Planned budget", currency="budget_currency", uses=_GIVEN), MONEY
    )
    starts_on: Mapped[date | None] = day("Start", uses=_GIVEN | Use.FILTER)
    ends_on: Mapped[date | None] = day("End", uses=_GIVEN | Use.FILTER)
    owner_id: Mapped[UUID | None] = _person("Owner", _GIVEN | Use.FILTER)
    status: Mapped[str] = choice(
        "Status",
        MarketingStatus,
        default=MarketingStatus.DRAFT,
        uses=_SEEN | Use.FILTER,
    )


class CampaignMember(Record):
    """Who works on a campaign."""

    __tablename__ = "marketing_campaign_members"
    __kind__ = kind(
        "campaign_member",
        "Campaign team member",
        read=READ,
        change=CHANGE,
        lifecycle=none("belongs to its campaign"),
        sees=THROUGH_PARENT,
        parent="marketing_campaign_id",
        title="role",
        ends=removed_only("when taken off the campaign"),
    )
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id",
            "marketing_campaign_id",
            "member_id",
            name="uq_marketing_campaign_members_one",
        ),
        {"schema": SCHEMA},
    )

    marketing_campaign_id: Mapped[UUID] = link(
        "marketing_campaign", "Campaign", uses=_SEEN | Use.CREATE | Use.FILTER
    )
    member_id: Mapped[UUID] = _person("Person", _SEEN | Use.CREATE)
    role: Mapped[str] = text("Role", 120, uses=_GIVEN)


class CampaignAdvert(Record):
    """That an advert on a network belongs to a campaign, and who said so. The
    advert is named as the network names it: the list of adverts is rebuilt from
    facts, so its row ids do not last."""

    __tablename__ = "marketing_campaign_adverts"
    __kind__ = kind(
        "campaign_advert",
        "Campaign advert",
        read=READ,
        change=CHANGE,
        lifecycle=none("linked until removed"),
        sees=THROUGH_PARENT,
        parent="marketing_campaign_id",
        title="name",
        no_import="an advert is chosen from those the networks reported",
        ends=removed_only("when taken off the campaign"),
    )
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id",
            "source_system",
            "account_ref",
            "advert_ref",
            name="uq_marketing_campaign_adverts_one",
        ),
        {"schema": SCHEMA},
    )

    marketing_campaign_id: Mapped[UUID] = link(
        "marketing_campaign", "Campaign", uses=_SEEN | Use.CREATE | Use.FILTER
    )
    source_system: Mapped[str] = text("Network", 255, uses=_SEEN)
    account_ref: Mapped[str] = text("Account", 255, uses=_SEEN)
    advert_ref: Mapped[str] = text("Advert reference", 255, uses=_SEEN)
    name: Mapped[str] = text("Advert", 500, uses=_SEEN)
    matched: Mapped[str] = choice("Linked", MatchedHow, uses=_SEEN)


# what a merge and a retiring do with each column that may name a person
says(CampaignMember.member_id, moves("place in a campaign", "false", keeps_one=True))
says(
    MarketingCampaign.owner_id,
    moves(
        "campaign they run",
        "status NOT IN ('completed', 'cancelled')",
        in_merge="status NOT IN ('completed', 'cancelled')",
    ),
)


NEWS_READ: str = "campaigns.news_signup.read"
NEWS_CHANGE: str = "campaigns.news_signup.change"


class NewsOutcome(enum.StrEnum):
    #: To be asked later: the day's number was used up, or nothing could send.
    WAITING = "waiting"
    ASKED = "asked"
    #: Never asked; ``why`` says for what reason.
    NOT_ASKED = "not_asked"
    CONFIRMED = "confirmed"
    #: "This wasn't me": the address is on the stop list.
    NOT_ME = "not_me"


class NewsSignup(Record):
    """Somebody typed an address into the news sign-up form. A confirmed one is
    the proof of the yes: the words shown, when asked, when pressed."""

    __tablename__ = "campaign_news_signups"
    __kind__ = kind(
        "news_signup",
        "News sign-up",
        read=NEWS_READ,
        change=NEWS_CHANGE,
        lifecycle=none(
            "made by the public form; only the holder's press or the daily jobs move it"
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="email",
        plural="News sign-ups",
        # what a visitor typed is gone with the row: the history never holds it
        unrecorded=("email", "name"),
        no_export="addresses typed by visitors, most never confirmed",
        never_from_file="made only by the public form and its holder's press",
        ends=removed_only(
            "when nobody confirmed it within the days set; a confirmed one is kept"
        ),
    )
    __table_args__ = ({"schema": SCHEMA},)

    email: Mapped[str] = text("E-mail", 320, uses=Use.LIST | Use.SEARCH)
    name: Mapped[str] = text("Name typed", 120, uses=Use.LIST)
    outcome: Mapped[str] = choice(
        "Outcome",
        NewsOutcome,
        default=NewsOutcome.WAITING,
        uses=Use.LIST | Use.FILTER,
    )
    why: Mapped[str] = text("Why not asked", 40, uses=Use.LIST)
    words: Mapped[str] = text("Words shown with the link", 500, uses=Use.PAGE)
    consent_text: Mapped[str] = text("Words on the form", 2000, uses=Use.PAGE)
    asked_at: Mapped[datetime | None] = moment("Asked", uses=Use.LIST)
    confirmed_at: Mapped[datetime | None] = moment("Confirmed", uses=Use.LIST)
    party_id: Mapped[UUID | None] = link_outside(
        "kernel",
        "party",
        "Record that got the yes",
        prerequisite=PARTY_PERSON_CATALOG_V1.name,
        uses=Use.LIST,
    )
    #: Set only where the press made a new person, who is seen through this.
    new_party_id: Mapped[UUID | None] = link_outside(
        "kernel",
        "party",
        "New person",
        prerequisite=PARTY_PERSON_CATALOG_V1.name,
        uses=Use.PAGE,
    )


# the proof of a yes, and never what holds a person from being retired
says(NewsSignup.party_id, moves("news sign-up", "false"))
says(NewsSignup.new_party_id, moves("news sign-up", "false"))
