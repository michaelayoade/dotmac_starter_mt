"""Map settings: background, map files, look, start position and day playback.

Everything is empty or neutral by default, so no outside service is contacted
until an administrator names one. The map components (dotmac-ui ``map_view``
and ``map_playback``) work with none of them set.

The folder of map files is a platform setting: it names a place on the server,
so a tenant cannot choose it.
"""

from __future__ import annotations

from typing import Final
from uuid import UUID

from sqlalchemy.orm import Session

from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve_value

MAP_DOMAIN: Final[SettingDomain] = SettingDomain("map")
# What the settings screen shows beside each field.
DESCRIPTIONS: Final[dict[str, str]] = {
    "file_directory": "Server folder whose .pmtiles files the app serves.",
    "background_address": "A .pmtiles file name, or a tile address with {z}, {x}, {y}.",
    "background_credit": "Credit shown on the map.",
    "show_points": "Draw points on maps.",
    "show_lines": "Draw lines on maps.",
    "show_areas": "Draw areas on maps.",
    "start_latitude": "Latitude a map opens at.",
    "start_longitude": "Longitude a map opens at.",
    "start_zoom": "Zoom at the start position.",
    "refresh_seconds": "How often positions are reread.",
    "colour_neutral": "Neutral colour, as #rrggbb.",
    "colour_info": "Information colour, as #rrggbb.",
    "colour_positive": "Positive colour, as #rrggbb.",
    "colour_warning": "Warning colour, as #rrggbb.",
    "colour_negative": "Negative colour, as #rrggbb.",
    "stop_minutes": "Shortest time standing still that is a stop.",
    "gap_minutes": "Shortest silence that breaks the line.",
    "stop_radius_metres": "Distance that still counts as standing still.",
}


def _text(key: str, label: str, env_var: str | None = None) -> SettingSpec[str]:
    return SettingSpec(
        domain=MAP_DOMAIN,
        key=key,
        value_type=SettingValueType("string"),
        default="",
        label=label,
        description=DESCRIPTIONS[key],
        env_var=env_var,
    )


def _number(
    key: str, label: str, default: int, low: int, high: int
) -> SettingSpec[int]:
    return SettingSpec(
        domain=MAP_DOMAIN,
        key=key,
        value_type=SettingValueType("integer"),
        default=default,
        min_value=low,
        max_value=high,
        label=label,
        description=DESCRIPTIONS[key],
    )


def _switch(key: str, label: str) -> SettingSpec[bool]:
    return SettingSpec(
        domain=MAP_DOMAIN,
        key=key,
        value_type=SettingValueType("boolean"),
        default=True,
        label=label,
        description=DESCRIPTIONS[key],
    )


FILE_DIRECTORY = _text("file_directory", "Folder of map files", "MAP_FILE_DIRECTORY")
BACKGROUND_ADDRESS = _text("background_address", "Map file name or tile address")
BACKGROUND_CREDIT = _text("background_credit", "Map credit line")
TENANT_SPECS: Final[tuple[SettingSpec, ...]] = (
    BACKGROUND_ADDRESS,
    BACKGROUND_CREDIT,
    _switch("show_points", "Show points"),
    _switch("show_lines", "Show lines"),
    _switch("show_areas", "Show areas"),
    _text("start_latitude", "Start latitude"),
    _text("start_longitude", "Start longitude"),
    _number("start_zoom", "Start zoom", 6, 1, 19),
    _number("refresh_seconds", "Refresh every (seconds)", 30, 5, 3600),
    _text("colour_neutral", "Neutral colour (#rrggbb)"),
    _text("colour_info", "Information colour (#rrggbb)"),
    _text("colour_positive", "Positive colour (#rrggbb)"),
    _text("colour_warning", "Warning colour (#rrggbb)"),
    _text("colour_negative", "Negative colour (#rrggbb)"),
    _number("stop_minutes", "A stop lasts at least (minutes)", 5, 1, 1440),
    _number("gap_minutes", "A gap in the data is longer than (minutes)", 10, 1, 1440),
    _number("stop_radius_metres", "Standing still within (metres)", 50, 1, 1000),
)
register_specs([FILE_DIRECTORY, *TENANT_SPECS])


def stored_map_settings(db: Session, tenant_id: UUID) -> dict[str, object]:
    """The tenant's map settings by key, for the page that draws a map."""
    return {
        spec.key: resolve_value(db, MAP_DOMAIN, spec.key, tenant_id=tenant_id)
        for spec in TENANT_SPECS
    }


def stored_map_directory(db: Session) -> str:
    """The platform's folder of map files; empty when none is set."""
    value = resolve_value(db, MAP_DOMAIN, FILE_DIRECTORY.key, tenant_id=None)
    return str(value or "")


__all__ = [
    "BACKGROUND_ADDRESS",
    "BACKGROUND_CREDIT",
    "FILE_DIRECTORY",
    "MAP_DOMAIN",
    "TENANT_SPECS",
    "stored_map_directory",
    "stored_map_settings",
]
