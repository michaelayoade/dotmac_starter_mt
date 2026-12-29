# ruff: noqa: E501
"""The visible words of the shared list parts, each declared once with an id.

A template reads a word as ``w.get("<id>", "<default>")``; the default written in
the template must equal the one declared here (a test compares them), so a host
overrides any word by passing ``words={"<id>": "..."}`` and no word exists
without an id. ``{count}`` and ``{label}`` are replaced by the part.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

__all__ = ["LIST_WORDS"]

LIST_WORDS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "list.select_row": "Select row",
        "list.select_page": "Select all rows on this page",
        "list.select_all_matching": "Select all {count} matching",
        "list.all_selected": "All {count} matching selected",
        "list.page_selected": "{count} on this page selected",
        "list.clear_selection": "Clear selection",
        "list.unavailable": "Unavailable",
        "list.tabs": "Views",
        "list.more": "More",
        "list.filters": "Filters",
        "list.apply": "Apply",
        "list.reset": "Reset",
        "list.search": "Search",
        "list.clear_search": "Clear search",
        "list.columns": "Columns",
        "list.columns_apply": "Save columns",
        "list.columns_reset": "Reset columns",
        "list.column_up": "Move {label} up",
        "list.column_down": "Move {label} down",
        "list.view": "View",
        "list.view_table": "Table",
        "list.view_cards": "Cards",
        "list.rows_per_page": "Rows",
        "list.pages": "Pages",
        "list.previous": "Previous page",
        "list.next": "Next page",
        "list.page": "Page {count}",
        "list.no_match_title": "No matches",
        "list.no_match_message": "Nothing fits the filters in use.",
        "list.clear_filters": "Clear filters",
        "list.failed_title": "The list could not be loaded",
        "list.failed_message": "The records are still there; this view could not read them.",
        "list.retry": "Retry",
        "figure.unavailable": "Unavailable",
        "figure.retry": "Retry",
        "figure.empty_title": "Nothing to show yet",
        "figure.empty_message": "Figures appear here as the modules that supply them are installed.",
        "figure.sections": "Sections",
    }
)
