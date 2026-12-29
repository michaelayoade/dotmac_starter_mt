"""The words of the shared list pages, declared once, and how a request reads them.

Every word here is a declared id with a default (the manifest lists them), so a
tenant can rename it and nothing visible is typed in a template. A list's own
words (title, columns, filters, tabs, actions) belong to its module and are read
from that module's words; these belong to the staff workspace.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any, Final

from dotmac_kernel.web_surfaces import LocalizedText

__all__ = ["OWNER", "WORDS", "WordBook", "declared_words"]

OWNER: Final[str] = "staff_workspace"
_PREFIX: Final[str] = "staff_workspace.list."

#: short key -> default. ``{count}``, ``{noun}``, ``{action}``, ``{target}`` and the
#: other braces are replaced by the part or the route.
WORDS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "cancel": "Cancel",
        "confirm": "Confirm",
        "more": "More actions",
        "actions": "Actions",
        "selected": "{count} selected",
        "title": "{action} {target}",
        "target": "{count} {noun}",
        "noun": "record",
        "noun_plural": "records",
        "export": "Export",
        "board": "Board",
        "debit": "Debit",
        "credit": "Credit",
        "table": "Table",
        "export_csv": "CSV",
        "export_xlsx": "Excel",
        "export_refused": "Those rows cannot be exported.",
        "filter_unavailable": "This filter is no longer available",
        "preview": "Preview",
        "preview_close": "Close preview",
        "open_record": "Open",
        "back": "Back to the list",
        "go_to": "Go to",
        "allowed_amount": "Allowed",
        "why_lowered": "Why, if lowered",
        "run": "Confirm",
        "nothing_selected": "Nothing is selected.",
        "preview_summary": "{count} will change, {skipped} skipped",
        "result_summary": "{done} done, {refused} refused, {changed} changed",
        "outcome_done": "Done",
        "outcome_refused": "Refused",
        "outcome_changed": "Changed meanwhile",
        "outcome_fault": "Stopped by a fault",
        "outcome_not_tried": "Not tried",
        "skip_not_found": "Not found",
        "skip_not_applicable": "Does not apply",
        "skip_no_version": "Cannot be checked for changes",
        "skip_own_account": "Your own account",
        "skip_count": "{reason}: {count}",
        "reason_permission": "Not allowed",
        "too_large": "Too many selected (the limit is {limit}).",
        "export_too_large": "Too many rows to export (the limit is {limit}).",
        "export_changed": "The records changed while exporting. Try again.",
        "set_changed": "The selection changed. Start again.",
        "token_used": "This was already done.",
        "token_invalid": "This confirmation is no longer valid. Start again.",
        "not_allowed": "This is not available.",
        "views": "Saved views",
        "view_name": "Name of this view",
        "view_for": "For (a role sees the name and the search words)",
        "view_only_me": "Only me",
        "view_save": "Save view",
        "view_remove": "Remove",
        "views_invalid": "This view cannot be saved.",
        "columns_saved": "Columns saved.",
        "columns_invalid": "These columns cannot be saved.",
        "figures": "Figures",
        "skipped_heading": "Skipped",
        "search": "Search",
        "apply": "Apply filters",
        "clear": "Clear filters",
        "refreshing": "Updating the list",
        "figures_loading": "Loading figures",
        "refresh_failed": "The list could not be updated.",
        "retry": "Retry",
        "empty_title": "Nothing here yet",
        "empty_message": "Records appear here as they are added.",
        "record_details": "Details",
        "record_related": "Related",
        "record_actions": "Actions",
        "record_none": "Nothing recorded yet.",
        "record_files": "Files",
        "record_file_add": "Add file",
        "record_file_show_to_customer": "Show to the customer",
        "record_file_show_to_reseller": "Show to the reseller",
        "record_file_show_to_installer": "Show to the installer",
        "record_file_remove": "Remove",
        "record_file_replaced_by": "Replaced by",
        "record_file_why": "Why",
        "record_comments": "Comments",
        "record_comment_add": "Add comment",
        "record_comment_mention": "Mention",
        "record_comment_change": "Change",
        "record_comment_edited": "changed",
        "record_comment_hide": "No longer show",
        "record_comment_to_customer": "Shown to the customer",
        "record_comment_to_reseller": "Shown to the reseller",
        "record_comment_to_installer": "Shown to the installer",
        "record_older": "Older",
        "record_newer": "Newer",
        "record_back": "Back",
        "form_save": "Save",
        "form_choose": "Choose",
        "page_more": "More",
        "form_changed": (
            "This record changed since you opened the form. What you typed is "
            "kept; the saved values are shown beside it. Save again to replace them."
        ),
        "form_now": "Now",
        "form_again": "Again:",
        "form_needed": "Needed",
        "record_all": "All",
        "form_invalid": "Some values need attention.",
        "form_sent": "This was already sent.",
        "secrets": "Passwords and keys",
        "secret_set": "Set",
        "secret_not_set": "Not set",
        "secret_new": "New value",
        "secret_save": "Save",
        "secret_clear": "Clear",
        "secret_show": "Show",
        "secret_reason": "Why you need to see it",
        "secret_reason_needed": "Say why you need to see it.",
        "line_add": "Add line",
        "line_up": "Up",
        "line_down": "Down",
        "line_remove": "Remove",
        "line_keep": "Keep",
        "line_total": "Total",
        "line_removed": "Removed when saved",
        "line_changed": "Changed by someone else",
        "preview_title": "What this will do",
        "preview_new": "New",
        "preview_changed": "Changed",
        "preview_removed": "Removed",
        "preview_others": "{count} more changes in {module}",
        "preview_nothing": "No record changes",
        "preview_differs": "The outcome is another one now. Nothing was saved.",
        "preview_show": "Continue",
        "preview_confirm": "Confirm",
        "preview_refused": "This action can't be shown first.",
        "preview_messages": "{count} messages would be sent",
        "preview_rows": "{count} other changes",
    }
)


def declared_words() -> tuple[LocalizedText, ...]:
    """What the staff workspace manifest declares."""
    return tuple(LocalizedText(_PREFIX + key, text) for key, text in WORDS.items())


class WordBook:
    """Reads words for one request: the tenant's rename if there is one, else the
    declared default. Works with no wording registry installed (defaults only)."""

    def __init__(
        self,
        registry: Any | None,
        db: Any,
        tenant_id: Any,
        loader: Callable[[Any, Any, Any, str], Mapping[str, str]] | None = None,
    ) -> None:
        self._registry = registry
        self._db = db
        self._tenant = tenant_id
        self._loader = loader
        self._cache: dict[str, Mapping[str, str]] = {}

    def _words(self, owner: str) -> Mapping[str, str]:
        if self._registry is None or self._loader is None:
            return {}
        if owner not in self._cache:
            try:
                self._cache[owner] = self._loader(
                    self._db, self._registry, self._tenant, owner
                )
            except Exception:  # a failing rename lookup must not hide the page
                self._cache[owner] = {}
        return self._cache[owner]

    def text(self, word: LocalizedText, owner: str) -> str:
        """A module's declared text."""
        return self._words(owner).get(word.message_id) or word.default

    def mine(self, key: str) -> str:
        """A shared-list word by its short key."""
        message_id = _PREFIX + key
        return self._words(OWNER).get(message_id) or WORDS[key]

    def mapping(self) -> dict[str, str]:
        """Every shared-list word by short key, for the parts that take ``words``."""
        return {key: self.mine(key) for key in WORDS}
