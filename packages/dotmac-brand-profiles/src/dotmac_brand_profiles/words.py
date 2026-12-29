"""Every word the brand pages show, declared once as `LocalizedText`.

A tenant can rename any of them (kernel `wording`), so nothing visible is typed
in a template or a route: the page receives a `words` mapping built from these
declarations plus the tenant's own choices. The text here is only the default.
Messages that name something carry a `{placeholder}`; a rename may not change it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from dotmac_kernel.web_surfaces import LocalizedText

_DEFAULTS: Final[Mapping[str, str]] = {
    "module_name": "Organisation and branding",
    "organisation_title": "Organisation",
    "branding_title": "Branding",
    "history_title": "Brand history",
    "history_link": "History",
    "use_default": "Use the default",
    "source_company": "Company",
    "source_default": "Default",
    "legal_name": "Legal name",
    "legal_address": "Legal address",
    "tax_number": "Tax number",
    "support_email": "Support e-mail",
    "support_phone": "Support phone",
    "support_url": "Support web page",
    "sender_name": "Sender name",
    "sender_email": "Sender e-mail",
    "display_name": "Company name",
    "product_name": "Product name",
    "tagline": "Tagline",
    "primary_color": "Main colour",
    "accent_color": "Accent colour",
    "logo": "Logo",
    "logo_dark": "Logo for dark backgrounds",
    "icon": "Icon",
    "remove": "Remove",
    "choose": "Choose a file",
    "replace": "Replace",
    "none": "No file chosen",
    "reason": "Reason for the change",
    "discard_draft": "Discard draft",
    "save": "Save",
    "preview": "Preview",
    "section_names": "Names",
    "section_colours": "Colours",
    "section_logos": "Logos",
    "section_legal": "Legal",
    "section_support": "Support",
    "section_sending": "Sending",
    "group_organisation": "Organisation",
    "group_branding": "Branding",
    "restore": "Restore",
    "restore_subject": "Version {version}",
    "more": "More",
    "back": "Back",
    "preview_heading": "Preview",
    "contrast_ok": "Text stays readable on these colours.",
    "contrast_poor": "Text is hard to read on these colours.",
    "version": "Version",
    "saved_at": "Saved",
    "saved_by": "By",
    "current": "Current",
    "status": "State",
    "file_too_large": "The file is larger than {limit} bytes.",
    "file_type": "Use a PNG, JPEG or WebP picture.",
    "file_unavailable": "Pictures cannot be saved here yet.",
    "color_invalid": "Use a colour such as #1F4E8C.",
    "name_required": "A name is required.",
    "legal_pair": "A legal name needs an address, and an address needs a name.",
    "email_invalid": "Enter a valid e-mail address.",
    "too_long": "Use at most {max} characters.",
    "single_line": "Use one line, without line breaks.",
    "url_invalid": "Enter a web address starting with https:// or http://.",
    "phone_invalid": "Use digits, spaces and + - ( ) only.",
    "restore_kept": (
        "A restore keeps the locks in force now, and keeps the current legal "
        "name and address when the old version had none."
    ),
    "stale": "A newer version ({current}) was saved. Your text is kept below.",
    "locked": "This is set at the {level} level and cannot be changed here.",
    "refused": "This change was not accepted.",
    "search": "Search settings",
    "search_submit": "Search",
    "groups": "Settings groups",
    "filters": "Filters",
    "advanced": "Advanced",
    "narrow": "Narrow the list",
    "unnamed": "Unnamed",
}

WORD_IDS: Final[tuple[str, ...]] = tuple(_DEFAULTS)
OWNER: Final[str] = "brand_profiles"


def word_id(name: str) -> str:
    return f"{OWNER}.{name}"


WORDS: Final[tuple[LocalizedText, ...]] = tuple(
    LocalizedText(word_id(name), text) for name, text in _DEFAULTS.items()
)


def default_words() -> dict[str, str]:
    return dict(_DEFAULTS)


def words_for(registry: object | None, db: object, tenant_id: object) -> dict[str, str]:
    """The words in force for a tenant: its renames over the defaults. Without a
    wording registry (a test, a bare app) the defaults apply."""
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
