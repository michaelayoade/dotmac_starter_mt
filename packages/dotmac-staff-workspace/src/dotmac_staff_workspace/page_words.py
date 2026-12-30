"""The words of the dashboard, report and step pages, declared once."""

from __future__ import annotations

from types import MappingProxyType
from typing import Any, Final

from dotmac_kernel.web_surfaces import LocalizedText

OWNER: Final = "staff_workspace"
_DEFAULTS: Final = {
    "blocks": "Blocks",
    "save": "Save",
    "reset": "Use the usual blocks",
    "choose_one": "Choose at least one block.",
    "unavailable": "Unavailable",
    "retry": "Retry",
    "unknown": "Unknown",
    "none": "Nothing here yet",
    "period_from": "From",
    "period_to": "To",
    "all": "All",
    "show": "Show",
    "records": "Records",
    "totals": "Totals",
    "export": "Export",
    "format": "Format",
    "too_many": "Too many records. Narrow the filters or the period.",
    "bad_filter": "That filter or date cannot be used.",
    "export_refused": "Those rows cannot be exported.",
    "next": "Next",
    "back": "Back",
    "finish": "Finish",
    "discard": "Discard",
    "saved": "Saved.",
    "refused": "That could not be saved. Nothing was changed.",
    "required": "Required",
    "invalid": "Not a valid value",
    "too_long": "Too long",
    "choose": "Choose",
    "steps": "Steps",
    "search": "Search",
    "done": "Done",
    "current": "Current",
    "upcoming": "To do",
    "map_show_map": "Show map",
    "map_hide_map": "Hide map",
    "map_no_background": "No map background is set",
    "map_refresh_failed": "The positions could not be read again",
    "map_label": "Name",
    "map_state": "Layer",
    "map_detail": "Detail",
    "map_position": "Position",
    "map_show_on_map": "Show on map",
    "map_points": "{count} points",
    "map_empty": "Nothing has a place yet",
    "map_latitude": "Latitude",
    "map_longitude": "Longitude",
    "map_use_centre": "Use the centre of the map",
    "map_file_missing": "The map file is not there",
    "map_more": "Not everything is shown: there are too many records",
    "planning_person": "Person",
    "planning_team": "Team",
    "planning_day": "Day",
    "planning_week": "Week",
    "planning_month": "Month",
    "planning_quarter": "Quarter",
    "planning_bars": "Over time",
    "planning_after": "After",
    "planning_after_hidden": "something not shown here",
    "planning_early": "Starts before that ends",
    "planning_done": "done",
    "planning_today": "Today",
    "planning_earlier": "Earlier",
    "planning_later": "Later",
    "planning_unassigned": "Unassigned",
    "planning_waiting": "Not planned",
    "planning_away": "Away",
    "planning_no_team": "No team",
}
WORDS: Final = MappingProxyType(
    {
        key: LocalizedText(f"staff_workspace.pages.{key}", default)
        for key, default in _DEFAULTS.items()
    }
)


def page_words(words: Any) -> dict[str, str]:
    """The tenant's words, from a ``WordBook``."""
    return {key: words.text(text, OWNER) for key, text in WORDS.items()}


__all__ = ["OWNER", "WORDS", "page_words"]
