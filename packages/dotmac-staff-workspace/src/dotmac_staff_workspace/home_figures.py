"""The home's figures: which to show, and each one read on its own.

Pure decisions over a registry: no request, no template, no ORM. The route
supplies ``read`` (one figure's value, read through the list's one reader with
the viewer's context) and ``address`` (the figure's list address with its
filters). Rules, from the foundation plan section 7:

* a figure shows only when the viewer holds BOTH the figure's permission and its
  list's read permission (an unknown or unreadable list drops the figure);
* a failing or slow figure shows "unavailable" with a Retry link, never zero, and
  never stops the others (each read is isolated; the time limit is the route's
  ``figure_guard`` around ``read``);
* a level, or a whole home, with nothing to show is absent (no figures at all is
  an empty result, not an error);
* the figure's link is the address of the same query, so number and list cannot
  disagree unless data changes in between.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final

from dotmac_kernel.lists import FigureSpec, ListRegistry
from dotmac_ui.figures import (
    DEFAULT_LEVELS,
    FigureView,
    LevelDeclaration,
    LevelView,
    resolve_levels,
)

_log = logging.getLogger(__name__)

#: A figure may take this long unless the tenant's setting says otherwise.
DEFAULT_FIGURE_SECONDS: Final[float] = 2.0

__all__ = [
    "DEFAULT_FIGURE_SECONDS",
    "FigureHidden",
    "FigureValue",
    "amount_text",
    "build_levels",
    "figure_guard",
    "visible_figures",
]


@dataclass(frozen=True, slots=True)
class FigureValue:
    """What a read returns: the text to show, and for a period figure its period
    and comparison text."""

    text: str
    period: str = ""
    comparison: str = ""


class FigureHidden(Exception):
    """This person may not see what the figure adds up: it is left out."""


def amount_text(currency: str, value: object) -> str:
    """An exact amount with its currency, never rounded: at least two decimals
    for money. Without a currency it is a plain number."""
    amount = Decimal(str(value))
    if not currency:
        return f"{amount:,f}"
    exponent = amount.normalize().as_tuple().exponent
    places = max(2, -exponent) if isinstance(exponent, int) else 2
    return f"{currency} {amount:,.{places}f}"


def visible_figures(
    registry: ListRegistry,
    holds: Callable[[str], bool],
    *,
    hidden: Iterable[str] = (),
    enabled: Iterable[str] = (),
    only_level: str | None = None,
) -> tuple[FigureSpec, ...]:
    """The figures this viewer may see, in position then key order. ``hidden``
    and ``enabled`` are the tenant's choices: a figure off by default shows only
    when enabled, and hidden always wins."""
    off = set(hidden)
    on = set(enabled)
    shown: list[FigureSpec] = []
    for figure in registry.figures():
        if only_level is not None and figure.level != only_level:
            continue
        if figure.key in off or not (figure.on_by_default or figure.key in on):
            continue
        try:
            target = registry.get(figure.list_code)
        except KeyError:
            continue
        if holds(figure.permission) and holds(target.read):
            shown.append(figure)
    return tuple(sorted(shown, key=lambda f: (f.position, f.key)))


@contextmanager
def figure_guard(db: Any, seconds: float = DEFAULT_FIGURE_SECONDS):
    """Run one figure's read in its own savepoint with a database time limit, so a
    slow or failing figure rolls back alone and cannot hold the page or the
    connection. ``seconds`` is the tenant's setting."""
    millis = max(1, int(seconds * 1000))
    with db.begin_nested():
        previous = db.execute(_current_timeout()).scalar()
        db.execute(_statement_timeout(), {"ms": millis})
        yield
        # Success: give the rest of the request its own limit back. (A failure
        # rolls the savepoint back, which restores it.)
        db.execute(_restore_timeout(), {"v": str(previous or "0")})


def _statement_timeout() -> Any:
    from sqlalchemy import text

    return text("SELECT set_config('statement_timeout', :ms || 'ms', true)")


def build_levels(
    registry: ListRegistry,
    holds: Callable[[str], bool],
    *,
    read: Callable[[FigureSpec], FigureValue],
    label: Callable[[Any], str],
    address: Callable[[FigureSpec], str],
    retry: Callable[[FigureSpec], str],
    declarations: Sequence[LevelDeclaration] = DEFAULT_LEVELS,
    overrides: Mapping[str, Mapping[str, object]] | None = None,
    hidden: Iterable[str] = (),
    enabled: Iterable[str] = (),
    only_level: str | None = None,
) -> tuple[LevelView, ...]:
    """The levels to draw. Each figure is read alone; one that fails is shown as
    unavailable with Retry and the rest are unaffected."""
    views: list[FigureView] = []
    for figure in visible_figures(
        registry, holds, hidden=hidden, enabled=enabled, only_level=only_level
    ):
        try:
            value = read(figure)
        except FigureHidden:
            continue
        except Exception:  # isolated on purpose: any failure is "unavailable"
            _log.warning("figure %s unavailable", figure.key, exc_info=True)
            views.append(
                FigureView(
                    label(figure.label),
                    state="unavailable",
                    retry_href=retry(figure),
                    level=figure.level,
                )
            )
            continue
        views.append(
            FigureView(
                label(figure.label),
                value.text,
                "period" if figure.kind == "amount" else "live",
                href=address(figure),
                period=value.period,
                comparison=value.comparison,
                level=figure.level,
            )
        )
    return resolve_levels(views, declarations, overrides)


def _current_timeout() -> Any:
    from sqlalchemy import text

    return text("SELECT current_setting('statement_timeout')")


def _restore_timeout() -> Any:
    from sqlalchemy import text

    return text("SELECT set_config('statement_timeout', :v, true)")
