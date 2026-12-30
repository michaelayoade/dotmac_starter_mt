"""The words of the customer's signing pages; an organisation can rename any."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from dotmac_kernel.web_surfaces import LocalizedText

OWNER: Final = "commercial_agreements"
_PREFIX: Final = f"{OWNER}.portal_"

DEFAULTS: Final[Mapping[str, str]] = {
    "heading": "Agreements",
    "order": "Order",
    "status": "Status",
    "to_sign": "Read and sign",
    "signed": "Signed",
    "withdrawn": "Withdrawn",
    "copy": "Download your copy",
    "none": "None",
    "name": "Your name",
    "email": "Your e-mail",
    "agree": "I agree",
    "sign": "Sign",
    "refused": "Not signed. Read the text again.",
}

WORDS: Final = tuple(
    LocalizedText(f"{_PREFIX}{key}", value) for key, value in DEFAULTS.items()
)


def words_in_force(renamed: Mapping[str, str]) -> dict[str, str]:
    """The organisation's renames over the defaults."""
    words = dict(DEFAULTS)
    for key, value in renamed.items():
        short = key.removeprefix(_PREFIX)
        if short in words:
            words[short] = value
    return words
