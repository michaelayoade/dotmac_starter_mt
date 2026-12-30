"""What a campaign came to: one row per campaign, read and never kept.

The mailings' figures are this module's own. Adverts and what became of the
leads are told by the modules that keep them, through ``campaigns.adverts`` and
``campaigns.results``; with none of them a figure says "Not known", never 0.
Money of two currencies is never added."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import func, select

from dotmac_campaigns.contracts import ObservationKind, taken_in
from dotmac_campaigns.marketing_models import (
    MONEY,
    CampaignAdvert,
    MarketingCampaign,
)
from dotmac_campaigns.models import Campaign, CampaignCounter
from dotmac_campaigns.settings import COUNT_BY

__all__ = [
    "ADVERT_POINT",
    "MONEY_POINT",
    "RESULTS_POINT",
    "RESULT_COLUMNS",
    "RESULT_FIGURES",
    "cost_each",
    "money",
    "partners",
    "results",
]

#: ``Partner(code, source)``; ``source.offered(db, tenant_id)`` gives
#: ``(key, label, source_system, account_ref, advert_ref, name)``;
#: ``source.figures(db, tenant_id, groups, can)`` with ``groups`` as campaign id
#: to identities gives, per id, ``seen`` and ``clicks`` (counts) and ``spend``
#: (currency to amount, only for who may see it): all in one reading.
ADVERT_POINT: Final = "campaigns.adverts"
#: ``Partner(code, source)``; ``source(db, tenant_id, campaigns, can, last=,
#: ends=)`` with ``campaigns`` as id to link code gives, per id, any of :data:`COUNTS`
#: (whole numbers) and :data:`SUMS` (currency to amount). ``can`` asks the
#: viewer's right: a source gives no money to who may not see it. ``last``: a
#: lead counts for the campaign of its last contact, else of its first. ``ends``:
#: the last day of each campaign that has one; a source says ``after_end`` of its
#: enquiries that came later (they still count).
RESULTS_POINT: Final = "campaigns.results"
#: ``Partner(code, source)``; ``source(db, tenant_id, sales, can)`` with
#: ``sales`` as campaign id to the sales a results source named under ``sales``
#: gives, per campaign it can answer for, ``invoiced`` and ``received``
#: (currency to amount, empty where there is none yet). A campaign left out is
#: not known.
MONEY_POINT: Final = "campaigns.money"
NOT_SHOWN: Final = "Not shown"
_MONEY_FIGURES: Final = (
    "advert_spend",
    "won_value",
    "invoiced",
    "received",
    "cost_per_lead",
    "cost_per_customer",
)

COUNTS: Final = (
    "enquiries",
    "after_end",
    "leads",
    "leads_taken_up",
    "quotes",
    "orders",
    "orders_waiting",
    "orders_cancelled",
    "customers",
)
SUMS: Final = ("won_value", "invoiced", "received")
NOT_KNOWN: Final = "Not known"

#: Column name and word, in the order of the road from advert to money.
RESULT_FIGURES: Final = (
    ("mailings_sent", "Messages sent"),
    ("mailings_delivered", "Delivered"),
    ("mailings_answered", "Answered"),
    ("advert_seen", "Adverts seen"),
    ("advert_clicks", "Advert clicks"),
    ("advert_spend", "Advert spend reported"),
    ("enquiries", "Enquiries (by link code)"),
    ("after_end", "Of them after the campaign's end"),
    ("leads", "Leads (by link code)"),
    ("leads_taken_up", "Leads taken up"),
    ("quotes", "Quotes"),
    ("orders", "Orders"),
    ("orders_waiting", "Orders waiting for payment"),
    ("orders_cancelled", "Orders cancelled before service began"),
    ("customers", "Customers"),
    ("won_value", "Value won"),
    ("invoiced", "Invoiced"),
    ("received", "Received"),
    ("cost_per_lead", "Advert cost per lead"),
    ("cost_per_customer", "Advert cost per customer"),
)


def partners(point: str) -> tuple[Any, ...]:
    try:
        return tuple(one.target for one in active_contributions(point))  # type: ignore[attr-defined]
    except ContributionError:
        return ()


def money(amounts: Mapping[str, Decimal]) -> str:
    """Each currency by itself: ``NGN 1,000.00; USD 5.00``."""
    return "; ".join(f"{code} {value:,.2f}" for code, value in sorted(amounts.items()))


def cost_each(spend: Mapping[str, Decimal], count: int | None) -> str:
    """Known only with spend in one currency and somebody to share it over."""
    if len(spend) != 1 or not count:
        return NOT_KNOWN
    code, value = next(iter(spend.items()))
    return money({code: value / count})


def _mailings(db: Any, tenant_id: UUID, ids: list[UUID]) -> dict[UUID, tuple[int, ...]]:
    rows = db.execute(
        select(
            Campaign.marketing_campaign_id,
            func.sum(CampaignCounter.intents_published),
            func.sum(CampaignCounter.delivered),
            func.sum(CampaignCounter.replied),
        )
        .join(
            CampaignCounter,
            (CampaignCounter.tenant_id == Campaign.tenant_id)
            & (CampaignCounter.campaign_id == Campaign.id),
        )
        .where(
            Campaign.tenant_id == tenant_id,
            Campaign.marketing_campaign_id.in_(ids),
        )
        .group_by(Campaign.marketing_campaign_id)
    ).all()
    return {row[0]: tuple(int(value or 0) for value in row[1:]) for row in rows}


def _adverts(
    db: Any, tenant_id: UUID, ids: list[UUID]
) -> dict[UUID, list[tuple[str, str, str]]]:
    out: dict[UUID, list[tuple[str, str, str]]] = {}
    for row in db.execute(
        select(
            CampaignAdvert.marketing_campaign_id,
            CampaignAdvert.source_system,
            CampaignAdvert.account_ref,
            CampaignAdvert.advert_ref,
        ).where(
            CampaignAdvert.tenant_id == tenant_id,
            CampaignAdvert.marketing_campaign_id.in_(ids),
        )
    ):
        out.setdefault(row[0], []).append((row[1], row[2], row[3]))
    return out


def results(
    db: Any,
    tenant_id: UUID,
    campaigns: Mapping[UUID, str],
    can: Callable[[str], bool],
) -> dict[UUID, dict[str, str]]:
    """Every figure of :data:`RESULT_FIGURES` for each campaign."""
    ids = list(campaigns)
    sent = _mailings(db, tenant_id, ids)
    linked = _adverts(db, tenant_id, ids)
    sources = partners(ADVERT_POINT)
    told: dict[UUID, dict[str, Any]] = {}
    last = resolve(db, COUNT_BY, tenant_id=tenant_id) == "last"
    ends = dict(
        db.execute(
            select(MarketingCampaign.id, MarketingCampaign.ends_on).where(
                MarketingCampaign.tenant_id == tenant_id,
                MarketingCampaign.id.in_(ids),
                MarketingCampaign.ends_on.is_not(None),
            )
        ).all()
    )
    for source in partners(RESULTS_POINT):
        answered = source(db, tenant_id, dict(campaigns), can, last=last, ends=ends)
        for key, found in answered.items():
            told.setdefault(key, {}).update(found)
    paid: dict[UUID, Mapping[str, Mapping[str, Decimal]]] = {}
    sales = {key: found["sales"] for key, found in told.items() if "sales" in found}
    if sales and can(MONEY):
        for source in partners(MONEY_POINT):
            paid.update(source(db, tenant_id, sales, can))
    seen = sources[0].figures(db, tenant_id, linked, can) if linked and sources else {}
    out = {}
    for key in ids:
        row = dict.fromkeys((name for name, _ in RESULT_FIGURES), NOT_KNOWN)
        counts = sent.get(key, (0, 0, 0))
        for name, value in zip(
            ("mailings_sent", "mailings_delivered", "mailings_answered"),
            counts,
            strict=True,
        ):
            row[name] = str(value)
        if not taken_in(ObservationKind.REPLY):
            row["mailings_answered"] = NOT_KNOWN
        spend: dict[str, Decimal] = {}
        if key in seen:
            figures = seen[key]
            spend = dict(figures.get("spend", {}))
            # what a network does not give is said beside the figure
            short = figures.get("coverage")
            note = f" ({'; '.join(short)})" if short else ""
            for name, said in (("advert_seen", "seen"), ("advert_clicks", "clicks")):
                if said in figures:
                    row[name] = f"{figures[said]}{note}"
            if spend:
                row["advert_spend"] = money(spend) + note
        found = told.get(key, {})
        for name in COUNTS:
            if name in found:
                row[name] = str(found[name])
        for name in SUMS:
            if found.get(name):
                row[name] = money(found[name])
        row["cost_per_lead"] = cost_each(spend, found.get("leads"))
        row["cost_per_customer"] = cost_each(spend, found.get("customers"))
        for name, amounts in paid.get(key, {}).items():
            if name in ("invoiced", "received"):
                row[name] = money(amounts) if amounts else "None yet"
        if not can(MONEY):
            row.update(dict.fromkeys(_MONEY_FIGURES, NOT_SHOWN))
        out[key] = row
    return out


_HELD: Final = "campaigns.page_results"


def _page(db: Any, scope: Any, ids: Any, viewer: Any, name: str) -> Any:
    """The figures of one page of campaigns, worked out once for all its columns:
    kept until a column is asked for a second time."""
    wanted = (scope.tenant_id, tuple(ids))
    held = db.info.get(_HELD)
    # the viewer itself is kept: a used-up id() can belong to somebody else,
    # who would then see the first person's figures
    if held is None or held[0] != wanted or held[3] is not viewer or name in held[1]:
        found = dict(
            db.execute(
                select(MarketingCampaign.id, MarketingCampaign.code).where(
                    MarketingCampaign.tenant_id == scope.tenant_id,
                    MarketingCampaign.id.in_(ids),
                )
            ).all()
        )
        figures = results(db, scope.tenant_id, found, viewer.holds)
        held = (wanted, set(), figures, viewer)
        db.info[_HELD] = held
    held[1].add(name)
    return held[2]


def _column(name: str) -> Callable[..., dict[Any, str]]:
    def read(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
        rows = _page(db, scope, ids, viewer, name)
        return {key: row[name] for key, row in rows.items()}

    return read


RESULT_COLUMNS: Final = tuple(
    computed(name, label, _column(name)) for name, label in RESULT_FIGURES
)
