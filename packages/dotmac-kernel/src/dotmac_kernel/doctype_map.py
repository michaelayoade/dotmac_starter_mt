"""Map layers from records.

A kind with a ``position`` or ``path`` field answers ``<address>/map.json``
in the shape the map part (``dotmac_ui`` ``map_view``) reads, behind the same
right as its list. A page lists the layers it shows as that part's data.
Positions are never written to logs or history here.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dotmac_kernel.doctype import EVERYONE_WITH_THE_RIGHT, field_of, offered_when
from dotmac_kernel.map_settings import stored_map_settings

#: The most records one layer answers with; past it the answer says so.
LIMIT: Final = 5000


def map_columns(model: Any) -> dict[str, str]:
    """Field name to ``point``, ``path`` or ``area``."""
    return {
        column.name: said.form
        for column in model.__table__.columns
        if (said := field_of(column)) and said.form in ("point", "path", "area")
    }


def _pair(text: str) -> list[float]:
    latitude, longitude = text.split(",")
    return [float(latitude), float(longitude)]


def features(
    db: Session,
    tenant_id: UUID,
    model: Any,
    address: str,
    *,
    limit: int = LIMIT,
) -> dict[str, Any]:
    """One layer's points, lines and areas. The caller has checked the read right; a
    kind narrower than "everyone with the right" is refused here."""
    kind = model.__kind__
    if kind.sees != EVERYONE_WITH_THE_RIGHT:
        raise ValueError(f"{kind.code}: a map layer shows every record to its reader")
    shown = stored_map_settings(db, tenant_id)
    title = getattr(model, kind.title)
    out: dict[str, Any] = {"points": [], "lines": [], "areas": [], "more": False}
    for name, form in map_columns(model).items():
        if form == "area":
            _areas(db, tenant_id, model, name, address, limit, out)
            continue
        wanted = "show_points" if form == "point" else "show_lines"
        if not shown.get(wanted, True):
            continue
        column = getattr(model, name)
        rows = db.execute(
            sa.select(model.id, title, column)
            .where(model.tenant_id == tenant_id, column.is_not(None), column != "")
            .order_by(model.id)
            .limit(limit + 1)
        ).all()
        out["more"] = out["more"] or len(rows) > limit
        for record_id, label, held in rows[:limit]:
            item = {
                "id": f"{kind.code}:{record_id}",
                "label": str(label),
                "href": f"{address}/{record_id}",
            }
            if form == "point":
                latitude, longitude = _pair(held)
                out["points"].append({**item, "lat": latitude, "lng": longitude})
            else:
                parts = [[_pair(point) for point in held.split(";")]]
                out["lines"].append({**item, "parts": parts})
    return out


def _areas(
    db: Session,
    tenant_id: UUID,
    model: Any,
    name: str,
    address: str,
    limit: int,
    out: dict[str, Any],
) -> None:
    """One ring for each piece of each record's area. An ended record is not
    drawn."""
    kind = model.__kind__
    rows = db.execute(
        sa.select(model.id, getattr(model, kind.title), getattr(model, name))
        .where(model.tenant_id == tenant_id, *offered_when(model, kind))
        .order_by(model.id)
        .limit(limit + 1)
    ).all()
    out["more"] = out["more"] or len(rows) > limit
    for record_id, label, pieces in rows[:limit]:
        for number, ring in enumerate(pieces or ()):
            out["areas"].append(
                {
                    "id": f"{kind.code}:{record_id}:{number}",
                    "label": str(label),
                    "href": f"{address}/{record_id}",
                    "ring": ring,
                }
            )


def map_slot(router: Any, model: Any, address: str) -> None:
    """Register ``<address>/map.json``. Before the record page's route, which
    would otherwise take "map.json" for a record id."""
    from fastapi import Depends, Request
    from fastapi.responses import JSONResponse

    from dotmac_kernel.deps import get_db, require_tenant
    from dotmac_kernel.web_deps import require_web_party, require_web_permission

    def layer(
        request: Request,
        db: Session = Depends(get_db),
        tenant: Any = Depends(require_tenant),
        party: Any = Depends(require_web_party),
    ) -> Any:
        base = request.scope.get("root_path", "") + request.url.path
        answer = features(db, tenant.id, model, base.removesuffix("/map.json"))
        return JSONResponse(answer, headers={"Cache-Control": "private, no-store"})

    layer.__annotations__ = {
        "request": Request,
        "db": Session,
        "tenant": Any,
        "party": Any,
        "return": Any,
    }
    router.add_api_route(
        f"{address}/map.json",
        layer,
        methods=["GET"],
        name=f"{model.__kind__.code}_map",
        dependencies=[Depends(require_web_permission(model.__kind__.read))],
        response_model=None,
    )
