# ruff: noqa: E501
"""Settings parts: the frame with groups, search and filters, the colour, image
and searchable-choice fields, and the brand mark for the menu and sign-in card.

Drawing only. A module declares its settings pages (B1/B4 supply the types);
these parts read the declaration by SHAPE, a mapping or any object with the
fields named in the templates, so this package imports nothing of theirs. Every
built-in word is an argument: ``SETTINGS_WORD_IDS`` lists the ids a host must
declare, and ``check_words`` refuses a missing one. Not built here: the column
chooser (U2), the change history (U4) and the value list.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any, Final

from dotmac_ui.components import BRAND_MARK, SETTINGS_FRAME

SETTINGS_WORD_IDS: Final[tuple[str, ...]] = (
    "search",
    "search_submit",
    "groups",
    "filters",
    "advanced",
    "remove",
    "choose",
    "replace",
    "none",
    "not_set",
    "default_value",
    "narrow",
)
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
FILTER_CODES: Final[tuple[str, ...]] = ("changed", "inherited", "attention")


def _get(raw: Any, name: str, default: Any = None) -> Any:
    if isinstance(raw, Mapping):
        return raw.get(name, default)
    return getattr(raw, name, default)


def check_words(words: Mapping[str, str]) -> Mapping[str, str]:
    """Every word id the parts need must be declared and non-empty."""
    missing = [w for w in SETTINGS_WORD_IDS if not str(words.get(w, "")).strip()]
    if missing:
        raise ValueError("undeclared settings words: " + ", ".join(missing))
    return words


def visible_groups(groups: Iterable[Any]) -> tuple[Mapping[str, Any], ...]:
    """Groups with at least one page the person may open, as drawable mappings.

    A group with no openable page is not shown (like the stage 1 menu). A page
    is read by shape: ``label``, ``href`` and ``allowed`` (the permission
    result; a missing result is a no).
    """
    out = []
    for group in groups:
        pages = tuple(
            {
                "label": _get(p, "label"),
                "href": _get(p, "href"),
                "active": bool(_get(p, "active", False)),
                "count": _get(p, "count"),
            }
            for p in _get(group, "pages", ())
            if _get(p, "allowed") is True
        )
        if pages:
            out.append(
                {
                    "label": _get(group, "label"),
                    "count": _get(group, "count"),
                    "active": any(p["active"] for p in pages),
                    "pages": pages,
                }
            )
    return tuple(out)


# -- the section contract -------------------------------------------------
#: A group is divided into its declared sections; one page shows one section. A section
#: with more settings than this fails ``validate_sections`` so its owner divides it.
SECTION_MAX_DEFAULT: Final[int] = 20
#: What a setting is, so the page can lay it out: short kinds share a row (two columns on
#: a desktop), a wide kind takes the full width, a switch is one line (label and box).
SETTING_KINDS: Final[tuple[str, ...]] = (
    "switch",
    "number",
    "choice",
    "colour",
    "text",
    "longtext",
)
WIDE_KINDS: Final[frozenset[str]] = frozenset({"longtext"})


class SectionTooLarge(ValueError):
    """A section holds more settings than the declared maximum."""

    def __init__(self, group: str, section: str, count: int, maximum: int) -> None:
        self.group, self.section, self.count, self.maximum = (
            group,
            section,
            count,
            maximum,
        )
        super().__init__(
            f"Settings section {group}/{section} has {count} settings, over {maximum}; "
            "divide it into sections by meaning"
        )


def validate_sections(
    groups: Iterable[Any],
    settings: Iterable[Any],
    *,
    max_per_section: int = SECTION_MAX_DEFAULT,
) -> dict[tuple[str, str], int]:
    """Check the declaration and return the number of settings in each section.

    Contract, read by shape. ``groups``: items with ``id``, ``label`` and ``sections``
    (items with ``id`` and ``label``, in menu order). ``settings``: items with ``key``,
    ``group`` and ``section`` (ids declared above) and ``kind`` (one of
    ``SETTING_KINDS``). Raises ``ValueError`` for an undeclared group or section, a
    repeated key or an unknown kind, and ``SectionTooLarge`` for a section above the
    maximum.
    """

    declared: dict[str, set[str]] = {}
    for group in groups:
        gid = str(_get(group, "id"))
        if gid in declared:
            raise ValueError(f"Settings group declared twice: {gid}")
        sections = [str(_get(sec, "id")) for sec in _get(group, "sections", ())]
        if not sections or len(set(sections)) != len(sections):
            raise ValueError(f"Settings group {gid} needs unique sections")
        declared[gid] = set(sections)
    counts: dict[tuple[str, str], int] = {}
    seen: set[str] = set()
    for setting in settings:
        key = str(_get(setting, "key"))
        group, section = str(_get(setting, "group")), str(_get(setting, "section"))
        if key in seen:
            raise ValueError(f"Setting declared twice: {key}")
        seen.add(key)
        if group not in declared or section not in declared[group]:
            raise ValueError(
                f"Setting {key} is in undeclared section {group}/{section}"
            )
        if _get(setting, "kind") not in SETTING_KINDS:
            raise ValueError(f"Setting {key} has no valid kind")
        counts[(group, section)] = counts.get((group, section), 0) + 1
    for (group, section), count in counts.items():
        if count > max_per_section:
            raise SectionTooLarge(group, section, count, max_per_section)
    return counts


def valid_color(value: str) -> bool:
    """A colour is ``#`` and six hex digits; anything else is refused."""
    return isinstance(value, str) and _HEX.fullmatch(value) is not None


#: What U2's owner adds to register these parts. Nothing here edits those files.
__all__ = [
    "BRAND_MARK",
    "FILTER_CODES",
    "REGISTRATION",
    "SECTION_MAX_DEFAULT",
    "SETTINGS_FRAME",
    "SETTINGS_WORD_IDS",
    "SETTING_KINDS",
    "WIDE_KINDS",
    "SectionTooLarge",
    "check_words",
    "valid_color",
    "validate_sections",
    "visible_groups",
]

REGISTRATION: Final[str] = """\
DONE (U2 owner): SETTINGS_FRAME and BRAND_MARK are in components.py (COMPONENTS, __all__) and
                exported; settings_css is in the build; settings.js is in the manifest; the logo
                slots are in shell_frame (brand) and login_card (brand), both optional, so a
                caller that passes brand_name or no brand draws exactly what it drew before.
Left for the host: load settings.js on settings pages.
Original list:

components.py : add SETTINGS_FRAME and BRAND_MARK (from dotmac_ui.settings_parts, or moved in) to COMPONENTS and __all__
__init__.py   : import both and list them in __all__
build.py      : from dotmac_ui._settings_css import settings_css
                in render_stylesheet, after screens_css(TOKEN_PREFIX): settings_css(TOKEN_PREFIX),
manifest      : the build lists static/dotmac-ui/js/settings.js with its sha256 and bytes
host          : <script src=".../dotmac-ui/js/settings.js" defer> on settings pages
logo slot     : shell_parts.html  replace  <span class="dmui-shell__brand">{{ brand_name }}</span>
                with {% from "dotmac_ui/components/brand_mark.html" import brand_mark %}<span class="dmui-shell__brand">{{ brand_mark(brand) }}</span>
                (shell_frame takes a `brand` mapping in place of `brand_name`)
                login_card.html  replace  <h1 class="dmui-login__title">{{ title }}</h1>
                with {% if brand is defined and brand %}{{ brand_mark(brand) }}{% endif %}<h1 class="dmui-login__title">{{ title }}</h1>
                (login_card takes an optional `brand`)
"""
