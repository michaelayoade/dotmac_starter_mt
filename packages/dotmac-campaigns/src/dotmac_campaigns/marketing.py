"""The campaign, its team and its adverts as records with pages."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    FilterSpec,
    ListContext,
)
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.records import EntriesSection
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_campaigns.marketing_links import advert_links, campaign_links
from dotmac_campaigns.marketing_models import (
    CHANGE,
    READ,
    CampaignAdvert,
    CampaignMember,
    MarketingCampaign,
    MarketingStatus,
    MatchedHow,
    NewsSignup,
)
from dotmac_campaigns.marketing_results import (
    ADVERT_POINT,
    RESULT_COLUMNS,
    partners,
)
from dotmac_campaigns.marketing_tasks import (
    TASK_ASK,
    TASK_REFUSALS,
    add_task,
    task_entries,
)

__all__ = [
    "ADVERT",
    "MARKETING",
    "MEMBER",
    "campaign_of",
    "clean_code",
    "names_code",
]

_CODE: Final = re.compile(r"[a-z0-9][a-z0-9-]{1,39}")
_BAD_CODE: Final = T(
    "campaigns.marketing.bad_code",
    "The link code is 2 to 40 small letters, figures or hyphens",
)
_TAKEN: Final = T(
    "campaigns.marketing.code_taken", "Another campaign has this link code"
)
_NOT_THERE: Final = T("campaigns.marketing.gone", "This record was not found")
_NO_ADVERT: Final = T(
    "campaigns.marketing.no_advert", "That advert is not offered any more"
)
_ADVERT_TAKEN: Final = T(
    "campaigns.marketing.advert_taken", "That advert belongs to a campaign already"
)
_NONE_NAMED: Final = T(
    "campaigns.marketing.none_named",
    "No unlinked advert has this link code in its name",
)


def clean_code(given: str) -> str | None:
    code = given.strip().lower()
    return code if _CODE.fullmatch(code) else None


def campaign_of(db: Session, tenant_id: UUID, code: str) -> UUID | None:
    """Which campaign a link code stands for; none for a code nobody has. For
    whoever keeps what came in (the application hands it over)."""
    wanted = clean_code(code)
    if wanted is None:
        return None
    return db.scalar(
        select(MarketingCampaign.id).where(
            MarketingCampaign.tenant_id == tenant_id,
            MarketingCampaign.code == wanted,
        )
    )


def running_campaigns(db: Session, tenant_id: UUID) -> list[tuple[UUID, str]]:
    """``(id, name)`` of the campaigns running now, by name."""
    rows = db.execute(
        select(MarketingCampaign.id, MarketingCampaign.name)
        .where(
            MarketingCampaign.tenant_id == tenant_id,
            MarketingCampaign.status == MarketingStatus.ACTIVE.value,
        )
        .order_by(MarketingCampaign.name)
    )
    return [(row.id, row.name) for row in rows]


def campaign_of_advert(db: Session, tenant_id: UUID, advert_ref: str) -> UUID | None:
    """Which campaign an advert, or a platform's campaign, was linked to; none
    where nobody said, or where two campaigns claim the same reference."""
    found = db.scalars(
        select(CampaignAdvert.marketing_campaign_id)
        .where(
            CampaignAdvert.tenant_id == tenant_id,
            CampaignAdvert.advert_ref == advert_ref,
        )
        .distinct()
        .limit(2)
    ).all()
    return found[0] if len(found) == 1 else None


def names_code(name: str, code: str) -> bool:
    """The code stands in the name as a whole word: ``xmas`` is not in
    ``xmas-eve`` nor in ``xmas2``."""
    pattern = rf"(?<![a-z0-9-]){re.escape(code)}(?![a-z0-9-])"
    return re.search(pattern, name.lower()) is not None


def _make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    held = dict(values)
    code = clean_code(str(held.pop("code", "") or ""))
    if code is None:
        raise ActionRefused(_BAD_CODE)
    if ctx.db.scalar(
        select(MarketingCampaign.id).where(
            MarketingCampaign.tenant_id == ctx.tenant_id,
            MarketingCampaign.code == code,
        )
    ):
        raise ActionRefused(_TAKEN)
    ctx.db.add(
        MarketingCampaign(
            id=record_id,
            tenant_id=ctx.tenant_id,
            status=MarketingStatus.DRAFT.value,
            code=code,
            **held,
        )
    )
    return record_id


def _offered(ctx: ListContext) -> list[tuple[str, str]]:
    return [
        (str(one[0]), str(one[1]))
        for source in partners(ADVERT_POINT)
        for one in source.offered(ctx.db, ctx.tenant_id)
    ]


def _known(ctx: ListContext) -> list[tuple[Any, ...]]:
    return [
        one
        for source in partners(ADVERT_POINT)
        for one in source.offered(ctx.db, ctx.tenant_id)
    ]


def _taken(ctx: ListContext) -> set[tuple[str, str, str]]:
    return {
        (row[0], row[1], row[2])
        for row in ctx.db.execute(
            select(
                CampaignAdvert.source_system,
                CampaignAdvert.account_ref,
                CampaignAdvert.advert_ref,
            ).where(CampaignAdvert.tenant_id == ctx.tenant_id)
        )
    }


def _link(
    ctx: ListContext,
    record_id: UUID,
    campaign_id: UUID,
    advert: tuple[Any, ...],
    how: MatchedHow,
) -> None:
    _key, _label, system, account, ref, name = advert
    ctx.db.add(
        CampaignAdvert(
            id=record_id,
            tenant_id=ctx.tenant_id,
            marketing_campaign_id=campaign_id,
            source_system=system,
            account_ref=account,
            advert_ref=ref,
            name=(name or ref)[:500],
            matched=how,
        )
    )


def _make_advert(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    wanted = str(values.get("advert") or "")
    found = next((one for one in _known(ctx) if str(one[0]) == wanted), None)
    if found is None:
        raise ActionRefused(_NO_ADVERT)
    if tuple(found[2:5]) in _taken(ctx):
        raise ActionRefused(_ADVERT_TAKEN)
    _link(
        ctx,
        record_id,
        values["marketing_campaign_id"],
        found,
        MatchedHow.BY_HAND,
    )
    return record_id


def _by_code(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Every unlinked advert whose name carries the link code; each link says
    it was made by the code."""
    row = ctx.db.get(MarketingCampaign, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_THERE)
    taken = _taken(ctx)
    found = [
        one
        for one in _known(ctx)
        if names_code(str(one[5] or ""), row.code) and tuple(one[2:5]) not in taken
    ]
    if not found:
        raise ActionRefused(_NONE_NAMED)
    for one in found:
        _link(ctx, uuid4(), record_id, one, MatchedHow.BY_CODE)


_OF_CAMPAIGN: Final = (
    FilterSpec(
        "marketing_campaign_id",
        T("campaigns.filter.campaign", "Campaign"),
        common=False,
        record="marketing_campaign",
    ),
)


def _remove(model: Any) -> Any:
    def remove(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        row = ctx.db.get(model, record_id)
        if row is None or row.tenant_id != ctx.tenant_id:
            raise ActionRefused(_NOT_THERE)
        ctx.db.delete(row)

    return remove


MARKETING: Final = resource(
    MarketingCampaign,
    create=_make,
    asks_rights=rights_where_installed(
        "projects.project.read", "projects.task.change", "projects.task.read"
    ),
    refusals=(_BAD_CODE, _TAKEN, _NOT_THERE, _NONE_NAMED),
    sections=(
        EntriesSection(
            "tasks",
            T("campaigns.tasks", "Tasks"),
            task_entries,
            read=READ,
        ),
        EntriesSection(
            "links",
            T(
                "campaigns.links_counted",
                "Links to copy. Results are counted by the link's code, "
                "which is no proof",
            ),
            campaign_links,
            read=READ,
        ),
    ),
    computed=RESULT_COLUMNS,
    actions=(
        record_action(
            "add_task",
            T("campaigns.task.add", "New task"),
            CHANGE,
            add_task,
            ask=TASK_ASK,
            refusals=TASK_REFUSALS,
        ),
        record_action(
            "adverts_by_code",
            T("campaigns.marketing.by_code", "Link adverts by code"),
            CHANGE,
            _by_code,
            refusals=(_NOT_THERE, _NONE_NAMED),
            confirm=T(
                "campaigns.marketing.by_code.effect",
                "Links every unlinked advert that has the link code in its name.",
            ),
        ),
    ),
)

#: Made by the public form only; staff read what became of each.
NEWS_SIGNUPS: Final = resource(
    NewsSignup, changes=False, creates_when=lambda _ctx: False
)

MEMBER: Final = resource(
    CampaignMember,
    changes=False,
    filter_words=_OF_CAMPAIGN,
    refusals=(_NOT_THERE,),
    actions=(
        record_action(
            "remove",
            T("campaigns.marketing.remove_member", "Remove from the team"),
            CHANGE,
            _remove(CampaignMember),
            refusals=(_NOT_THERE,),
            confirm=T("campaigns.marketing.remove_member.effect", "Remove them?"),
        ),
    ),
)

ADVERT: Final = resource(
    CampaignAdvert,
    sections=(
        EntriesSection(
            "links",
            T("campaigns.links", "Links to copy"),
            advert_links,
            read=READ,
        ),
    ),
    create=_make_advert,
    changes=False,
    filter_words=_OF_CAMPAIGN,
    ask=(
        ActionField(
            "advert",
            T("campaigns.marketing.advert", "Advert"),
            "select",
            required=True,
            options=_offered,
        ),
    ),
    refusals=(_NOT_THERE, _NO_ADVERT, _ADVERT_TAKEN),
    actions=(
        record_action(
            "unlink",
            T("campaigns.marketing.unlink", "Unlink"),
            CHANGE,
            _remove(CampaignAdvert),
            refusals=(_NOT_THERE,),
            confirm=T(
                "campaigns.marketing.unlink.effect",
                "The advert no longer counts for this campaign.",
            ),
        ),
    ),
)
