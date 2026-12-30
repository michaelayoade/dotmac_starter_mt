# ruff: noqa: E501
"""Styles for ``map_view`` (``dmui-map*``), plain rules. Tokens only.

``$name`` stands for ``var(--dmui-name)``. On a narrow screen the list comes
first and the map opens from a button.
"""

from __future__ import annotations

import re
from typing import Final

_BASE: Final[str] = """
.dmui-map { display: grid; gap: $space-sm; min-inline-size: 0; font-family: $font-body; font-size: $font-size-sm; color: $text-primary; }
.dmui-map__surface { display: grid; gap: $space-2xs; isolation: isolate; min-inline-size: 0; }
.dmui-map__surface[hidden], .dmui-map__toggle[hidden], .dmui-map__note[hidden], .dmui-map__failed[hidden], .dmui-map__empty[hidden] { display: none; }
.dmui-map__toggle { justify-self: start; }
.dmui-map__note, .dmui-map__failed, .dmui-map__empty { margin: 0; color: $text-secondary; }
.dmui-map__failed { color: $status-negative-foreground; }
.dmui-map__choose { display: flex; flex-wrap: wrap; align-items: end; gap: $space-sm; margin: 0; padding: 0; border: 0; min-inline-size: 0; }
.dmui-map__legend { padding: 0; margin-block-end: $space-2xs; font-weight: 600; }
.dmui-map__list { min-inline-size: 0; overflow-x: auto; }
.dmui-map__table { inline-size: 100%; border-collapse: collapse; }
.dmui-map__caption { position: absolute; inline-size: 1px; block-size: 1px; overflow: hidden; clip-path: inset(50%); }
.dmui-map__table th, .dmui-map__table td { padding: $space-2xs $space-xs; border-block-end: 1px solid $border-subtle; text-align: start; vertical-align: top; overflow-wrap: anywhere; }
.dmui-map__sort, .dmui-map__show { min-block-size: 2.75rem; padding: 0 $space-2xs; border: 0; background: none; color: inherit; font: inherit; text-align: start; cursor: pointer; }
.dmui-map__sort { font-weight: 600; }
.dmui-map__table thead th { vertical-align: middle; }
.dmui-map__show { display: inline-block; min-inline-size: 2.75rem; color: $action-primary-default; text-decoration: underline; }
.dmui-map__sort:focus-visible, .dmui-map__show:focus-visible { outline: 2px solid $border-focus; outline-offset: 2px; }
.dmui-map__pin { box-sizing: border-box; border: 3px solid $surface-primary; background: var(--dmui-map-tone-neutral, $text-secondary); box-shadow: 0 0 0 1px $border-strong; }
.dmui-map__pin--neutral { background: var(--dmui-map-tone-neutral, $text-secondary); }
.dmui-map__pin--square { border-radius: 0; }
.dmui-map__pin--circle { border-radius: $radius-full; }
.dmui-map__pin--diamond { transform-origin: center; clip-path: polygon(50% 0, 100% 50%, 50% 100%, 0 50%); border-width: 0; box-shadow: none; }
.dmui-map__pin--ring { border-radius: $radius-full; background: $surface-primary; border-width: 4px; border-color: var(--dmui-map-tone-neutral, $text-secondary); }
.dmui-map__pin--info { background: var(--dmui-map-tone-info, $status-info-foreground); }
.dmui-map__pin--positive { background: var(--dmui-map-tone-positive, $status-positive-foreground); }
.dmui-map__pin--warning { background: var(--dmui-map-tone-warning, $status-warning-foreground); }
.dmui-map__pin--negative { background: var(--dmui-map-tone-negative, $status-negative-foreground); }
.dmui-map__pin--ring.dmui-map__pin--info { background: $surface-primary; border-color: var(--dmui-map-tone-info, $status-info-foreground); }
.dmui-map__pin--ring.dmui-map__pin--positive { background: $surface-primary; border-color: var(--dmui-map-tone-positive, $status-positive-foreground); }
.dmui-map__pin--ring.dmui-map__pin--warning { background: $surface-primary; border-color: var(--dmui-map-tone-warning, $status-warning-foreground); }
.dmui-map__pin--ring.dmui-map__pin--negative { background: $surface-primary; border-color: var(--dmui-map-tone-negative, $status-negative-foreground); }
.dmui-map__shape { stroke: var(--dmui-map-tone-neutral, $text-secondary); fill: var(--dmui-map-tone-neutral, $text-secondary); }
.dmui-map__shape--neutral { stroke: var(--dmui-map-tone-neutral, $text-secondary); fill: var(--dmui-map-tone-neutral, $text-secondary); }
.dmui-map__shape--info { stroke: var(--dmui-map-tone-info, $status-info-foreground); fill: var(--dmui-map-tone-info, $status-info-foreground); }
.dmui-map__shape--positive { stroke: var(--dmui-map-tone-positive, $status-positive-foreground); fill: var(--dmui-map-tone-positive, $status-positive-foreground); }
.dmui-map__shape--warning { stroke: var(--dmui-map-tone-warning, $status-warning-foreground); fill: var(--dmui-map-tone-warning, $status-warning-foreground); }
.dmui-map__shape--negative { stroke: var(--dmui-map-tone-negative, $status-negative-foreground); fill: var(--dmui-map-tone-negative, $status-negative-foreground); }
.dmui-map__shape--line { fill: none; }
.dmui-playback__choose, .dmui-playback__controls { display: flex; flex-wrap: wrap; align-items: end; gap: $space-sm; margin: 0; min-inline-size: 0; }
.dmui-playback__controls { align-items: center; }
.dmui-playback__slider { flex: 1 1 12rem; min-inline-size: 0; min-block-size: 2.75rem; }
.dmui-playback__now { min-inline-size: 12ch; font-variant-numeric: tabular-nums; }
.dmui-playback__caption { padding: $space-xs $space-xs 0; text-align: start; font-weight: 600; }
@media (max-width: 40rem) {
  .dmui-map__table thead { display: flex; flex-wrap: wrap; }
  .dmui-map__table thead tr { display: flex; flex-wrap: wrap; gap: $space-sm; }
  .dmui-map__table thead th { border: 0; }
  .dmui-map__table tbody, .dmui-map__table tbody tr, .dmui-map__table tbody th, .dmui-map__table tbody td { display: block; }
  .dmui-map__table tbody tr { padding-block: $space-2xs; border-block-end: 1px solid $border-subtle; }
  .dmui-map__table tbody th, .dmui-map__table tbody td { border: 0; padding-block: 0; }
  .dmui-map__table tbody td:empty { display: none; }
  .dmui-map__table tbody td::before { content: attr(data-label) ": "; color: $text-secondary; }
  .dmui-map__table thead th:last-child { display: none; }
  .dmui-playback .dmui-map__table thead { display: none; }
  .dmui-playback .dmui-map__table tbody th::before { content: attr(data-label) ": "; color: $text-secondary; }
}
"""


def map_css(prefix: str) -> str:
    """The compiled rules, with ``$name`` bound to the token prefix."""
    return re.sub(r"\$([a-z0-9-]+)", lambda m: f"var({prefix}{m[1]})", _BASE).strip()
