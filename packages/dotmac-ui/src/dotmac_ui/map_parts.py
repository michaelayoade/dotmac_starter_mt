"""The map with its list (``map_view``): what a host passes in.

Data only; this module knows nothing about what the items stand for.

``features`` is ``{"points": [...], "lines": [...], "areas": [...]}``. Every
item has ``id`` and ``label``, and may have ``state`` (words), ``detail``
(words, for example a time), ``tone`` and ``href``. A point has ``lat``,
``lng`` and may have a ``shape``. A line has ``parts``, a list of lists of
``[lat, lng]``: a gap between two parts stays a gap. An area has ``ring``, a
list of ``[lat, lng]``. The same shape is what ``data_url`` answers.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Final

from dotmac_ui.components import MAP_VIEW

__all__ = [
    "MAP_VIEW",
    "MAP_WORD_IDS",
    "MAP_SHAPES",
    "MAP_TONES",
    "check_words",
    "map_background",
    "map_features",
    "map_assets",
    "map_options",
]

MAP_WORD_IDS: Final[tuple[str, ...]] = (
    "show_map",
    "hide_map",
    "no_background",
    "refresh_failed",
    "label",
    "state",
    "detail",
    "position",
    "show_on_map",
    "points",  # holds "{count}"
    "empty",
    "latitude",
    "longitude",
    "use_centre",
    "file_missing",
)
MAP_SHAPES: Final[tuple[str, ...]] = ("circle", "square", "diamond", "ring")
MAP_TONES: Final[tuple[str, ...]] = (
    "neutral",
    "info",
    "positive",
    "warning",
    "negative",
)
_VENDOR: Final[str] = "dotmac-ui/vendor"
_FILE_NAME: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.pmtiles")
_COLOUR: Final[re.Pattern[str]] = re.compile(r"#[0-9A-Fa-f]{6}")


def check_words(words: Mapping[str, str]) -> Mapping[str, str]:
    """Every word id must be declared and non-empty."""
    missing = [w for w in MAP_WORD_IDS if not str(words.get(w, "")).strip()]
    if missing:
        raise ValueError("undeclared map words: " + ", ".join(missing))
    return words


def map_background(
    address: str | None, credit: str | None = None, files_url: str = "/maps"
) -> dict[str, str]:
    """The background from the two settings an administrator fills in.

    The bare name of a ``.pmtiles`` file is read from ``files_url``, where the
    app serves its map files; a ``.pmtiles`` path on the app's own address is
    used as it is. An address with ``{z}``, ``{x}`` and ``{y}`` is a tile
    server: https, or a path on the app's own address. Anything else is no
    background, so a wrong entry never sends the browser elsewhere.
    """
    url = (address or "").strip()
    if _FILE_NAME.fullmatch(url):
        url = f"{files_url.rstrip('/')}/{url}"
    local = url.startswith("/") and not url.startswith(("//", "/\\"))
    kind = "none"
    if local and url.split("?")[0].endswith(".pmtiles"):
        kind = "file"
    elif (local or url.startswith("https://")) and all(
        mark in url for mark in ("{z}", "{x}", "{y}")
    ):
        kind = "tiles"
    if kind == "none":
        return {"kind": "none", "url": "", "credit": ""}
    return {"kind": kind, "url": url, "credit": (credit or "").strip()}


def map_options(stored: Mapping[str, object]) -> dict[str, object]:
    """Colours, layers and start position from the stored ``map.*`` settings.

    An entry that is not usable is left out, so the page keeps the default.
    """
    colours = {}
    for tone in MAP_TONES:
        value = str(stored.get(f"colour_{tone}") or "").strip()
        if _COLOUR.fullmatch(value):
            colours[tone] = value
    layers = [
        name
        for name in ("points", "lines", "areas")
        if stored.get(f"show_{name}", True) is not False
    ]
    start = None
    try:
        at = _position(
            float(str(stored.get("start_latitude") or "")),
            float(str(stored.get("start_longitude") or "")),
        )
        zoom = stored.get("start_zoom")
        if at:
            start = [*at, zoom if isinstance(zoom, int) else 6]
    except ValueError:
        pass
    return {"colours": colours, "layers": layers, "start": start}


def _position(lat: object, lng: object) -> tuple[float, float] | None:
    for value in (lat, lng):
        if isinstance(value, bool) or not isinstance(value, int | float):
            return None
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):  # type: ignore[operator]
        return None
    return float(lat), float(lng)  # type: ignore[arg-type]


def _ring(pairs: object) -> list[list[float]]:
    found = []
    for pair in pairs if isinstance(pairs, Sequence) else ():
        if len(pair) == 2 and (at := _position(pair[0], pair[1])):
            found.append([at[0], at[1]])
    return found


def map_features(
    points: Sequence[Mapping[str, object]] = (),
    lines: Sequence[Mapping[str, object]] = (),
    areas: Sequence[Mapping[str, object]] = (),
) -> dict[str, list[dict[str, object]]]:
    """Items in the one shape the page and ``data_url`` use.

    Keys the component does not know are dropped, so nothing else a host holds
    reaches the page. A position outside the world is dropped; a point without
    one stays in the list.
    """

    def common(item: Mapping[str, object]) -> dict[str, object]:
        href = str(item.get("href") or "")
        tone = item.get("tone")
        return {
            "id": str(item["id"]),
            "label": str(item["label"]),
            # The words shown for the state, given by the host; its tone colours it.
            "state_label": str(item.get("state_label") or ""),
            "detail": str(item.get("detail") or ""),
            "tone": tone if tone in MAP_TONES else "neutral",
            # Only paths on the app itself are links.
            "href": href if href.startswith("/") and not href.startswith("//") else "",
        }

    shaped: dict[str, list[dict[str, object]]] = {
        "points": [],
        "lines": [],
        "areas": [],
    }
    for item in points:
        at = _position(item.get("lat"), item.get("lng"))
        shape = item.get("shape")
        shaped["points"].append(
            common(item)
            | {
                "lat": at[0] if at else None,
                "lng": at[1] if at else None,
                "shape": shape if shape in MAP_SHAPES else "circle",
            }
        )
    for item in lines:
        parts = item.get("parts")
        rings = [_ring(p) for p in parts] if isinstance(parts, Sequence) else []
        shaped["lines"].append(common(item) | {"parts": [r for r in rings if r]})
    for item in areas:
        shaped["areas"].append(common(item) | {"ring": _ring(item.get("ring"))})
    return shaped


def map_assets(
    background: Mapping[str, str], *, playback: bool = False
) -> dict[str, tuple[str, ...]]:
    """The files a page with a map loads, in order, relative to the static mount."""
    scripts = [f"{_VENDOR}/leaflet/leaflet.js"]
    if background.get("kind") == "file":
        scripts.append(f"{_VENDOR}/protomaps-leaflet/protomaps-leaflet.js")
    scripts.append("dotmac-ui/js/map-view.js")
    if playback:
        scripts.append("dotmac-ui/js/map-playback.js")
    return {
        "styles": (f"{_VENDOR}/leaflet/leaflet.css",),
        "scripts": tuple(scripts),
    }
