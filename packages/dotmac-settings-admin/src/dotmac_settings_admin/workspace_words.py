"""The words the settings workspace draws, declared so a tenant may rename any.

Every id is `settings_admin.<name>`. A word may carry placeholders (`{who}`,
`{label}`); a rename may not drop one.
"""

from __future__ import annotations

from typing import Final

from dotmac_kernel.web_surfaces import LocalizedText

OWNER: Final[str] = "settings_admin"

_DEFAULTS: Final[dict[str, str]] = {
    "title": "Settings",
    "module_name": "Settings",
    "words_search": "Search words",
    "title_page": "Settings page",
    "not_set": "Not set",
    "default_value": "Default: {value}",
    "import_document": "Settings file",
    "import_line": "Line",
    "preview": "Preview",
    "apply": "Apply",
    "search": "Search settings",
    "search_submit": "Search",
    "groups": "Settings groups",
    "filters": "Filters",
    "col_setting": "Setting",
    "col_where": "Where",
    "col_source": "Source",
    "col_value": "Value",
    "advanced": "Advanced",
    "remove": "Remove",
    "narrow": "Narrow the list",
    "all": "All",
    "changed": "Changed",
    "attention": "Needs attention",
    "save": "Save",
    "reason": "Reason for the change",
    "source_default": "Default",
    "source_company": "Company",
    "source_platform": "Set by the platform",
    "secret_set": "Set",
    "secret_unset": "Not set",
    "secret_unreadable": "Cannot be read",
    "secret_new": "New value (leave empty to keep it)",
    "use_default": "Use the default",
    "link_held": (
        "Off: nothing is done, and nothing is made up later. Held back: {count}"
    ),
    "link_since": "Off since {date}",
    "link_unreadable": "The switch can't be read: nothing is done",
    "on": "On",
    "off": "Off",
    "history": "History",
    "tools": "Tools",
    "tool_flags": "Feature flags",
    "tool_words": "Words",
    "words_shipped": "Shipped word",
    "words_own": "Company's own",
    "words_none": "No word matches.",
    "words_module": "Module",
    "tool_import": "Import",
    "tool_export": "Export",
    "none_found": "No settings match.",
    "read_only": "Read-only",
    "controlled_by": "{label}: {state}",
    "saved": "Saved.",
    "nothing_changed": "Nothing was changed.",
    "refused": "This change was not accepted.",
    "invalid": "This value is not accepted.",
    "reason_required": "A reason is required.",
    "stale": "{who} changed this while you had it open. Nothing was saved.",
    "a_colleague": "A colleague",
    "proposed": "Waiting for approval.",
    "unnamed": "Unnamed",
    "not_chosen": "Not chosen",
    "not_found_choose": "not found, choose one",
    "restore": "Restore",
    "restore_reason": "Restored an earlier change",
    "when": "When",
    "by": "By",
    "before": "Before",
    "after": "After",
    "value_now": "Value now",
    "value_proposed": "Proposed value",
    "back": "Back",
    "approvals": "Approvals",
    "setting_approvals": "Setting approvals",
    "decision_reason": "Decision reason",
    "approve": "Approve",
    "reject": "Reject",
    "nothing_pending": "Nothing is waiting for approval.",
    "history_title": "History",
    "section_time": "Time",
    "section_formats": "Formats",
    "section_approval": "Second person",
    "page_lists": "Lists and exports",
    "section_limits": "Limits",
    "section_actions": "Actions",
    "field_lists_bulk_cap": "Most records in one bulk action",
    "field_lists_bulk_token_ttl_seconds": "Bulk selection lifetime (seconds)",
    "field_lists_export_row_limit": "Most rows in one export",
    "field_audit_bulk_row_limit": "Most rows one recorded bulk change may touch",
    "field_lists_change_reason_required": "Reason for changes",
    "field_lists_help_limit_per_minute": "Help actions per person per minute",
    "field_lists_request_key_hours": "Repeat protection (hours)",
    "page_regional": "Time and formats",
    "page_map": "Maps",
    "section_background": "Background",
    "section_look": "Layers and colours",
    "section_view": "Start and refresh",
    "section_playback": "Day playback",
    "field_map_background_address": "Map file name or tile address",
    "field_map_background_credit": "Map credit line",
    "field_map_show_points": "Show points",
    "field_map_show_lines": "Show lines",
    "field_map_show_areas": "Show areas",
    "field_map_colour_neutral": "Neutral colour",
    "field_map_colour_info": "Information colour",
    "field_map_colour_positive": "Positive colour",
    "field_map_colour_warning": "Warning colour",
    "field_map_colour_negative": "Negative colour",
    "field_map_start_latitude": "Start latitude",
    "field_map_start_longitude": "Start longitude",
    "field_map_start_zoom": "Start zoom",
    "field_map_refresh_seconds": "Refresh every (seconds)",
    "field_map_stop_minutes": "A stop lasts at least (minutes)",
    "field_map_gap_minutes": "A gap is longer than (minutes)",
    "field_map_stop_radius_metres": "Standing still within (metres)",
    "page_policy": "Approval of changes",
    "group_regional": "Regional",
    "group_policy": "Approval",
    "group_lists": "Lists",
    "field_display_timezone": "Time zone",
    "field_display_currency": "Company currency",
    "field_display_date_format": "Date format",
    "field_display_datetime_format": "Date and time format",
    "field_settings_admin_maker_checker": "Second person approves changes",
}

WORD_IDS: Final[tuple[str, ...]] = tuple(_DEFAULTS)


def word_id(name: str) -> str:
    return f"{OWNER}.{name}"


WORDS: Final[tuple[LocalizedText, ...]] = tuple(
    LocalizedText(word_id(name), text) for name, text in _DEFAULTS.items()
)


def default_words() -> dict[str, str]:
    return dict(_DEFAULTS)


def words_for(registry: object | None, db: object, tenant_id: object) -> dict[str, str]:
    """The words in force for a tenant: its renames over the defaults."""
    words = default_words()
    if registry is None:
        return words
    from dotmac_kernel.wording import load_words

    chosen = load_words(db, registry, tenant_id, OWNER)  # type: ignore[arg-type]
    for key, text in chosen.items():
        short = key.removeprefix(f"{OWNER}.")
        if short in words:
            words[short] = text
    return words


__all__ = ["OWNER", "WORDS", "WORD_IDS", "default_words", "word_id", "words_for"]
