"""The open page for somebody without a sign-in: a point on the map, and whether
we serve it. They may leave a wish where we don't.

By the kernel's access links without a code. Its switch is off at the start.
Nothing is written unless they leave a name and how to reach them, and the
answer is only the word: no reason, area or other customer.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, Final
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
from dotmac_kernel.branding import load_branding
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.record_actions import ShownOnce, give
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy.orm import Session

from dotmac_qualification import coverage
from dotmac_qualification.answers import answer_for
from dotmac_qualification.models import CoverageArea

PURPOSE: Final = "qualification.open"
_NOT_A_POINT = T(
    "qualification.open.not_a_point",
    "Give the place as latitude, longitude, as a map copies it",
)
_YES = T("qualification.open.yes", "We can serve this place")
_NO = T("qualification.open.no", "We can't serve this place yet")
_UNSURE = T("qualification.open.unsure", "We have to look at this place")
_KEPT = T(
    "qualification.open.kept",
    "We can't say yes yet. We have kept your wish and how to reach you",
)
REFUSED: Final = {
    "address": T(
        "qualification.refused.open_address", "Set the application's address first."
    ),
    "link": T("qualification.refused.open_link", "A link can't be made."),
}


def _area(db: Session, tenant_id: UUID, area_id: UUID) -> CoverageArea | None:
    row = db.get(CoverageArea, area_id)
    if row is None or row.tenant_id != tenant_id or not row.is_active:
        return None
    return row


def _show(db: Session, tenant_id: UUID, area_id: UUID) -> Mapping[str, Any] | None:
    row = _area(db, tenant_id, area_id)
    return None if row is None else {"name": row.name}


def _point(said: str) -> tuple[Decimal, Decimal]:
    try:
        latitude, longitude = (Decimal(part) for part in said.replace(",", " ").split())
        fits = abs(latitude) <= 90 and abs(longitude) <= 180
    except (ValueError, InvalidOperation):  # also "nan", which can't be compared
        fits = False
    if not fits:
        raise LinkRefused(_NOT_A_POINT)
    return latitude, longitude


def _ask(
    db: Session, tenant_id: UUID, area_id: UUID, given: Mapping[str, str]
) -> LinkDone:
    if _area(db, tenant_id, area_id) is None:
        raise LinkRefused(REFUSED["link"])
    latitude, longitude = _point(str(given.get("map_point") or ""))
    said = answer_for(db, tenant_id, (float(latitude), float(longitude)))[0]
    who = str(given.get("who") or "").strip()
    reach = str(given.get("reach") or "").strip()
    if said != "yes" and who and reach:
        scope = TenantScope(tenant_id)
        check = coverage.check_place(
            db, scope=scope, latitude=latitude, longitude=longitude
        )
        coverage.ask_building(
            db, scope=scope, asked_by=who[:200], check=check, notes=reach[:200]
        )
        return LinkDone(_KEPT, again=True)
    return LinkDone({"yes": _YES, "no": _NO}.get(said, _UNSURE), again=True)


OPEN: Final = LinkPurpose(
    code=PURPOSE,
    title=T("qualification.open.title", "Open page: are we at your place?"),
    right="qualification.coverage_area.change",
    kind="coverage_area",
    fields=("name",),
    show=_show,
    code_asked=False,
    act=LinkAct(
        T("qualification.open.ask", "Ask"),
        _ask,
        fields=(
            (
                "map_point",
                T("qualification.open.point", "Where (latitude, longitude)"),
                "text",
            ),
            ("who", T("qualification.open.who", "Your name, to leave a wish"), "text"),
            (
                "reach",
                T("qualification.open.reach", "Phone or e-mail, to leave a wish"),
                "text",
            ),
        ),
    ),
    days=90,
)


def make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A new link to the page, shown once, to put on a website."""
    base = str(load_branding(ctx.db, ctx.tenant_id).get("app_url") or "").rstrip("/")
    if not base:
        raise ActionRefused(REFUSED["address"])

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
            raise ActionRefused(REFUSED["link"]) from None
        return ShownOnce("Open page", base + path)

    give("open_link", shown)


def end(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    if _area(ctx.db, ctx.tenant_id, record_id) is None:
        raise ActionRefused(REFUSED["link"])
    end_links(ctx.db, tenant_id=ctx.tenant_id, purpose=PURPOSE, record_id=record_id)


__all__ = ["OPEN", "PURPOSE", "REFUSED", "end", "make"]
