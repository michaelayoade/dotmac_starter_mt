"""Every word the portal shows. An organisation can rename any of them (kernel
``wording``); the text here is only the default."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final
from uuid import UUID

from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import WordingRegistry, load_words
from sqlalchemy.orm import Session

OWNER: Final = "portal"

_DEFAULTS: Final[Mapping[str, str]] = {
    "home": "Home",
    "menu": "Menu",
    "my_details": "My details",
    "sign_in": "E-mail, phone and sign-in",
    "area_service": "My services",
    "area_money": "Money",
    "area_help": "Help",
    "area_documents": "Documents",
    "area_me": "My details",
    "area_more": "More",
    "waiting": "Waiting for you",
    "in_all": "To pay in all",
    "no_service": "You have no service with us now.",
    "ask_for": "You can ask for",
    "reach": "Reach us at",
    "download": "Download",
    "next": "Next",
    "none": "None",
    "open": "Open",
    "by_day": "by {day}",
    "reason": "Reason",
    "changed": "This changed since it was shown. Read it again.",
    "already_received": "This was already received on {day}.",
    "too_long": "This is too long to accept here. Ask us to accept it for you.",
    "save": "Save",
    "back": "Back",
    "go_to": "Go to",
    "new": "New",
    "mark_read": "Mark all as read",
    "newer": "Newer",
    "older": "Older",
    "saved": "Saved",
    "send": "Send",
    "change": "Change my details",
    "yes": "Yes",
    "no": "No",
    "set": "Set",
    "not_set": "Not set",
    "remove": "Remove",
    "file": "File",
    "add_file": "Add file",
    "show_to_customer": "Show to the customer",
    "hide_from_customer": "Stop showing the customer",
    "show_to_reseller": "Show to the reseller",
    "hide_from_reseller": "Stop showing the reseller",
    "show_to_installer": "Show to the installer",
    "hide_from_installer": "Stop showing the installer",
    "new_value": "New value",
    "again": "The same again",
    "find": "Search",
    "account": "Account",
    "confirm": "Confirm",
    "not_shown": "This can't be shown first.",
    "preview_new": "New",
    "preview_changed": "Changed",
    "preview_removed": "Removed",
    "preview_others": "{count} more changes in {module}",
}

WORDS: Final = tuple(
    LocalizedText(f"{OWNER}.{key}", text) for key, text in _DEFAULTS.items()
)


def words_for(
    registry: WordingRegistry | None, db: Session, tenant_id: UUID
) -> dict[str, str]:
    """The words in force for an organisation: its renames over the defaults."""
    words = dict(_DEFAULTS)
    if registry is None:
        return words
    for key, text in load_words(db, registry, tenant_id, OWNER).items():
        short = key.removeprefix(f"{OWNER}.")
        if short in words:
            words[short] = text
    return words
