"""Draws a declared ``MapPage``.

Each layer is the records of one kind with a place on the map. A layer is shown
only to someone who may open that kind's list, and every item opens its record.
The list under the map works with no background, so nothing outside is needed.
A background is map files this application serves itself, or else the tile
supplier a module gives (the connections page), which the
browser asks itself. The content policy of the page allows pictures from nothing else.
An address typed into the map settings is not used when it is outside.
"""

from __future__ import annotations

import logging
from typing import Any, Protocol
from uuid import UUID

from dotmac_kernel.contributions import partner
from dotmac_kernel.doctype import EVERYONE_WITH_THE_RIGHT
from dotmac_kernel.doctype_map import features
from dotmac_kernel.doctype_resource import resource_of
from dotmac_kernel.map_settings import stored_map_settings
from dotmac_kernel.page_types import MapPage
from dotmac_kernel.templating import render
from dotmac_ui.map_parts import MAP_WORD_IDS, map_assets, map_background
from fastapi import Request
from fastapi.responses import Response

from dotmac_staff_workspace.list_routes import open_list
from dotmac_staff_workspace.page_common import asking, private
from dotmac_staff_workspace.web import not_available

_log = logging.getLogger(__name__)


class TileSource(Protocol):
    """A tile supplier, as the connections page names it."""

    credit: str
    host: str
    #: With ``{z}``, ``{x}``, ``{y}``, for the browser.
    browser_url: str


def _source(db: Any, tenant_id: UUID) -> TileSource | None:
    find = partner("staff_workspace.tile_source")  # None: nobody gives one
    return None if find is None else find(db, tenant_id)


def _background(shown: dict[str, object]) -> dict[str, str]:
    address = str(shown.get("background_address") or "").strip()
    if "://" in address or address.startswith("//"):
        address = ""
    return map_background(address, str(shown.get("background_credit") or ""))


def get(request: Request, page: MapPage, db: Any, tenant: Any, party: Any) -> Response:
    who = asking(request, db, tenant, party, page)
    if who is None:
        return not_available()
    found: dict[str, Any] = {"points": [], "lines": [], "areas": []}
    more = False
    for layer in page.layers:
        opened = open_list(request, db, tenant, party, layer.list_code)
        item = resource_of(layer.list_code)
        if (
            opened is None
            or item is None
            or item.model.__kind__.sees != EVERYONE_WITH_THE_RIGHT
        ):
            continue
        try:
            answer = features(db, tenant.id, item.model, opened.page_path)
        except Exception:  # isolated on purpose: one layer never stops the others
            _log.warning("map layer %s unavailable", layer.key, exc_info=True)
            continue
        name = who.label(layer.label)
        more = more or answer["more"]
        for shape in ("points", "lines", "areas"):
            found[shape].extend(
                {**entry, "state_label": name, "tone": layer.tone}
                for entry in answer[shape]
            )
    shown = stored_map_settings(db, tenant.id)
    background = _background(shown)
    pictures = "'self' data:"
    if background["kind"] == "none" and (source := _source(db, tenant.id)):
        background = map_background(source.browser_url, source.credit)
        pictures += f" https://{source.host}"
    answer = private(
        render(
            request,
            "staff_workspace/map.html",
            {
                "title": who.label(page.title),
                "features": found,
                "more": more,
                "background": background,
                "assets": map_assets(background),
                "map_words": {key: who.words[f"map_{key}"] for key in MAP_WORD_IDS},
                "words": who.words,
            },
        )
    )
    # the application's own policy is added to this one; both hold
    answer.headers["Content-Security-Policy"] = f"img-src {pictures}"
    return answer


def post(
    request: Request, page: MapPage, db: Any, tenant: Any, party: Any, form: Any
) -> Response:
    """A map saves nothing."""
    return not_available()
