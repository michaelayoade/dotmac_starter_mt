# ruff: noqa: E501
"""Value shapes for figures and sections (drawing only).

A figure is a count (or an amount) that opens the list it came from. The part
draws what it is given; it never turns an unreadable figure into zero, and a
live count needs no comparison (it says it is current). A figure over a period
must carry both the period and the comparison, or it is not drawn as a number.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Final

__all__ = [
    "DEFAULT_LEVELS",
    "FIGURE_STATES",
    "LEVEL_STYLES",
    "BarView",
    "FigureView",
    "LevelDeclaration",
    "LevelView",
    "SectionView",
    "resolve_levels",
    "visible_sections",
]

#: live (a count as of now), period (needs period and comparison), unavailable.
FIGURE_STATES: Final[tuple[str, ...]] = ("live", "period", "unavailable")


@dataclass(frozen=True, slots=True)
class FigureView:
    label: str
    value: str = ""
    state: str = "live"
    href: str = ""
    period: str = ""
    comparison: str = ""
    retry_href: str = ""
    level: str = ""  # the key of the level it belongs to on the central home

    def __post_init__(self) -> None:
        if not self.label.strip():
            raise ValueError("a figure needs a label")
        if self.state not in FIGURE_STATES:
            raise ValueError(f"unknown figure state {self.state!r}")
        if self.state == "period" and not (self.period and self.comparison):
            raise ValueError("a figure over a period needs the period and a comparison")
        if self.state != "unavailable" and not str(self.value).strip():
            raise ValueError("a figure that is available needs a value")


@dataclass(frozen=True, slots=True)
class BarView:
    """One bar: its label, the number, the text to show and the address of the
    records behind it. ``group`` separates scales (a currency each)."""

    label: str
    value: Decimal
    text: str
    href: str = ""
    group: str = ""


@dataclass(frozen=True, slots=True)
class SectionView:
    title: str
    href: str = ""
    figures: Sequence[FigureView] = field(default=())


def visible_sections(
    sections: Sequence[SectionView], per_section: int | None = None
) -> list[SectionView]:
    """Sections with figures, each cut to ``per_section`` (a setting) if given."""
    out = []
    for section in sections:
        figures = tuple(section.figures)
        if per_section is not None:
            figures = figures[: max(per_section, 0)]
        if figures:
            out.append(SectionView(section.title, section.href, figures))
    return out


#: How a level is drawn: strong (needs attention), normal, or compact.
LEVEL_STYLES: Final[tuple[str, ...]] = ("strong", "normal", "compact")


@dataclass(frozen=True, slots=True)
class LevelDeclaration:
    """A level of the central home: a key, its default label and order, and how it is drawn.

    A figure names its level by key. An app may declare other levels; a tenant may
    rename, reorder or hide any of them (``overrides`` in ``resolve_levels``)."""

    key: str
    label: str
    order: int
    style: str = "normal"

    def __post_init__(self) -> None:
        if not self.key.strip() or not self.label.strip():
            raise ValueError("a level needs a key and a label")
        if self.style not in LEVEL_STYLES:
            raise ValueError(f"unknown level style {self.style!r}")


@dataclass(frozen=True, slots=True)
class LevelView:
    key: str
    label: str
    style: str
    figures: Sequence[FigureView] = field(default=())


#: The defaults: what needs attention, my own work, and how things are going.
DEFAULT_LEVELS: Final[tuple[LevelDeclaration, ...]] = (
    LevelDeclaration("attention", "Needs attention", 10, "strong"),
    LevelDeclaration("work", "My work", 20, "normal"),
    LevelDeclaration("performance", "Performance", 30, "compact"),
)


def resolve_levels(
    figures: Sequence[FigureView],
    declarations: Sequence[LevelDeclaration] = DEFAULT_LEVELS,
    overrides: Mapping[str, Mapping[str, object]] | None = None,
) -> tuple[LevelView, ...]:
    """Group figures by level, in the tenant's order, with the tenant's labels.

    ``overrides`` maps a level key to ``{label, order, hidden}``. A level with no
    figures, or hidden, is absent. A figure naming no declared level is refused."""
    declared = {d.key: d for d in declarations}
    if len(declared) != len(declarations):
        raise ValueError("a level is declared twice")
    changes = overrides or {}
    grouped: dict[str, list[FigureView]] = {key: [] for key in declared}
    for figure in figures:
        if figure.level not in declared:
            raise ValueError(f"figure {figure.label!r} names no declared level")
        grouped[figure.level].append(figure)

    def order_of(key: str) -> tuple[int, int]:
        order = changes.get(key, {}).get("order", declared[key].order)
        return (
            order if isinstance(order, int) else declared[key].order,
            list(declared).index(key),
        )

    out = []
    for key in sorted(declared, key=order_of):
        change = changes.get(key, {})
        if change.get("hidden") is True or not grouped[key]:
            continue
        label = change.get("label")
        out.append(
            LevelView(
                key,
                label
                if isinstance(label, str) and label.strip()
                else declared[key].label,
                declared[key].style,
                tuple(grouped[key]),
            )
        )
    return tuple(out)
