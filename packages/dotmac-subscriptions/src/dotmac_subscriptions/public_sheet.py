"""A public sheet for each plan on sale to anybody: name, what it gives and what
it costs. ``/plan-sheet?plan=CODE``, without sign-in, and only while the company
has switched it on. A plan kept for named customers or resellers has none.

An app that composes this module opts in to ``PUBLIC_PATHS``."""

from __future__ import annotations

import html
from datetime import UTC, datetime
from decimal import Decimal
from typing import Final

from dotmac_kernel.deps import get_db
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.public_routes import PublicRouter
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve_value
from dotmac_kernel.web_surfaces import LocalizedText
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_subscriptions.declared import SETTINGS_RIGHT
from dotmac_subscriptions.models import Offer, OfferVersion, OfferVersionPrice
from dotmac_subscriptions.open_to import open_plans
from dotmac_subscriptions.sold import sold_every

PUBLIC_SHEETS: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("subscriptions_plan_sheet"),
    key="public_plan_sheets",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Anybody may read the sheet of a plan on sale",
)
register_specs([PUBLIC_SHEETS])

#: An app that composes this module opts in to these (``public_route_paths``).
PUBLIC_PATHS: Final = frozenset({"/plan-sheet"})
_GONE: Final = "This plan isn't published."
#: The quotation's words.
_WITHOUT_TAX: Final = "All amounts are without tax."

public_router = APIRouter()


def _number(value: Decimal) -> str:
    return f"{value.normalize():,f}"


def sheet(db: Session, plan: Offer, now: datetime) -> str | None:
    """The page of the plan's version on sale now; None: it has none."""
    version = db.scalar(
        select(OfferVersion)
        .where(
            OfferVersion.tenant_id == plan.tenant_id,
            OfferVersion.offer_id == plan.id,
            OfferVersion.state == "published",
            OfferVersion.effective_from <= now,
            or_(
                OfferVersion.effective_until.is_(None),
                OfferVersion.effective_until > now,
            ),
        )
        .order_by(OfferVersion.version.desc())
        .limit(1)
    )
    if version is None:
        return None
    prices = db.scalars(
        select(OfferVersionPrice)
        .where(
            OfferVersionPrice.tenant_id == plan.tenant_id,
            OfferVersionPrice.offer_version_id == version.id,
        )
        .order_by(OfferVersionPrice.currency, OfferVersionPrice.price_key)
    ).all()
    if version.pricing_mode == "contract_price":
        rows = [("Price", "agreed with each customer")]
    else:
        every = sold_every(db, plan.tenant_id)
        rows = [
            (
                price.price_key if len(prices) > 1 else "Price",
                f"{price.currency} {_number(price.amount)} {every}",
            )
            for price in prices
        ]
    currencies = {price.currency for price in prices}
    # a set-up price without its currency is not said
    if version.setup_price and len(currencies) == 1:
        rows.append(
            ("Set-up, once", f"{currencies.pop()} {_number(version.setup_price)}")
        )
    if version.down_kbps:
        rows.append(("Download", f"{version.down_kbps / 1000:g} Mbps"))
    if version.up_kbps:
        rows.append(("Upload", f"{version.up_kbps / 1000:g} Mbps"))
    said = "".join(
        f"<tr><th>{html.escape(name)}</th><td>{html.escape(value)}</td></tr>"
        for name, value in rows
    )
    return (
        "<!doctype html><meta charset='utf-8'>"
        f"<title>{html.escape(plan.name)}</title><h1>{html.escape(plan.name)}</h1>"
        f"<p>{html.escape(plan.description or '')}</p><table>{said}</table>"
        f"<p>{_WITHOUT_TAX}</p>"
    )


@public_router.get("/plan-sheet", response_class=HTMLResponse)
def plan_sheet(
    request: Request, plan: str = "", db: Session = Depends(get_db)
) -> HTMLResponse:
    """One answer for off, unknown and not public: it says nothing about them."""
    tenant = getattr(request.state, "tenant", None)
    page = None
    if tenant is not None and (
        resolve_value(db, PUBLIC_SHEETS.domain, PUBLIC_SHEETS.key, tenant_id=tenant.id)
        is True
    ):
        found = next(
            (one for one in open_plans(db, tenant.id, None) if one.code == plan), None
        )
        if found is not None:
            page = sheet(db, found, datetime.now(UTC))
    if page is None:
        return HTMLResponse(f"<p>{_GONE}</p>", status_code=404)
    return HTMLResponse(page)


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"subscriptions.plan_sheet.{code}", english)


module = ModuleManifest(
    code="subscriptions_plan_sheet",
    version="0.1.0",
    dependencies=("subscriptions",),
    setting_domains=("subscriptions_plan_sheet",),
    public_routes=(PublicRouter(router=public_router),),
    settings_pages=(
        SettingsPageSpec(
            code="subscriptions.plan_sheet",
            title=_word("title", "Public plan sheets"),
            group="subscriptions",
            fields=(
                SettingsField(
                    "subscriptions_plan_sheet",
                    PUBLIC_SHEETS.key,
                    "switch",
                    section="plan_sheet",
                ),
            ),
            sections=(SettingsSection("plan_sheet", _word("section", "Who may read")),),
            read=SETTINGS_RIGHT,
            manage=SETTINGS_RIGHT,
        ),
    ),
)

__all__ = ["PUBLIC_PATHS", "module"]
