"""Workspace menu: which workspaces a person sees and where they are.

Pure: no request, no database, no permission check. The caller passes entries
that are already filtered to what the person may open, plus ``placement`` for
every INSTALLED entry (permitted or not), which is how a workspace with nothing
installed (greyed) is told apart from one whose pages the person may not see
(hidden).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

__all__ = [
    "EntryView",
    "MenuView",
    "NavEntry",
    "Workspace",
    "WorkspaceView",
    "build_menu",
    "validate_placement",
]


@dataclass(frozen=True, slots=True)
class Workspace:
    code: str
    label: str
    icon: str
    order: int = 0

    def __post_init__(self) -> None:
        if not self.code or not self.label:
            raise ValueError("A workspace needs a code and a label")


@dataclass(frozen=True, slots=True)
class NavEntry:
    code: str
    label: str
    href: str
    order: int = 0
    #: The entry it sits beneath. Not in the menu for this person: it stands alone.
    parent: str = ""
    #: A local address that answers a number to put beside the entry.
    count: str = ""

    def __post_init__(self) -> None:
        if not self.code or not self.label:
            raise ValueError("A menu entry needs a code and a label")
        if self.parent == self.code:
            raise ValueError(f"Menu entry {self.code} cannot sit beneath itself")
        if (
            not self.href.startswith("/")
            or self.href.startswith("//")
            or "\\" in self.href
        ):
            raise ValueError(f"Menu entry {self.code}: href must be a local path")


@dataclass(frozen=True, slots=True)
class EntryView:
    code: str
    label: str
    href: str
    active: bool
    beneath: bool = False
    count: str = ""


@dataclass(frozen=True, slots=True)
class WorkspaceView:
    code: str
    label: str
    icon: str
    href: str | None  # None: greyed, not clickable
    entries: tuple[EntryView, ...]
    active: bool
    open: bool
    empty: bool  # nothing installed for it

    @property
    def single(self) -> bool:
        return len(self.entries) == 1


@dataclass(frozen=True, slots=True)
class MenuView:
    workspaces: tuple[WorkspaceView, ...]


def validate_placement(
    workspaces: Iterable[Workspace],
    placement: Mapping[str, str],
    entry_codes: Iterable[str],
) -> None:
    """Fail at start: unique workspace codes, every entry placed in a known one."""
    codes = [w.code for w in workspaces]
    if len(set(codes)) != len(codes):
        raise ValueError("A workspace code is declared twice")
    known = set(codes)
    unplaced = sorted(set(entry_codes) - set(placement))
    if unplaced:
        raise ValueError(f"Menu entries without a workspace: {', '.join(unplaced)}")
    unknown = sorted({w for w in placement.values() if w not in known})
    if unknown:
        raise ValueError(f"Placement names unknown workspaces: {', '.join(unknown)}")


def _matches(path: str, href: str) -> bool:
    base = href.split("?", 1)[0].rstrip("/")
    return path == base or path.startswith(base + "/")


def _beneath(entries: Sequence[NavEntry]) -> tuple[tuple[NavEntry, bool], ...]:
    """Each entry followed by the ones beneath it: one level."""
    shown = {e.code for e in entries if not e.parent}
    top = [e for e in entries if e.parent not in shown]
    return tuple(
        pair
        for entry in top
        for pair in (
            (entry, False),
            *((e, True) for e in entries if e.parent == entry.code),
        )
    )


def build_menu(
    workspaces: Sequence[Workspace],
    placement: Mapping[str, str],
    entries: Sequence[NavEntry],
    path: str,
    show_empty: bool = False,
) -> MenuView:
    """The menu for one request.

    ``entries`` are the permitted entries only. A workspace that has installed
    entries but none permitted is left out; one with nothing installed is
    included greyed when ``show_empty`` is true. Raises ``ValueError`` for an
    entry with no workspace.
    """
    validate_placement(workspaces, placement, (e.code for e in entries))
    clean = path.split("?", 1)[0].rstrip("/")
    ordered = sorted(entries, key=lambda e: (e.order, e.label, e.code))
    current: NavEntry | None = None
    for entry in ordered:
        if _matches(clean, entry.href) and (
            current is None
            or len(entry.href.rstrip("/")) > len(current.href.rstrip("/"))
        ):
            current = entry
    installed = set(placement.values())
    views: list[WorkspaceView] = []
    for workspace in sorted(workspaces, key=lambda w: (w.order, w.label, w.code)):
        own = tuple(e for e in ordered if placement[e.code] == workspace.code)
        if not own:
            if workspace.code in installed or not show_empty:
                continue
            views.append(
                WorkspaceView(
                    workspace.code,
                    workspace.label,
                    workspace.icon,
                    None,
                    (),
                    False,
                    False,
                    True,
                )
            )
            continue
        has_current = current is not None and current in own
        views.append(
            WorkspaceView(
                workspace.code,
                workspace.label,
                workspace.icon,
                own[0].href,
                tuple(
                    EntryView(e.code, e.label, e.href, e is current, beneath, e.count)
                    for e, beneath in _beneath(own)
                ),
                has_current,
                has_current,
                False,
            )
        )
    return MenuView(tuple(views))
