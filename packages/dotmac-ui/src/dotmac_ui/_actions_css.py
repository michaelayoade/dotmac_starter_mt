# ruff: noqa: E501
"""Styles for the action parts (`dmui-action*`, `dmui-row-menu*`, `dmui-confirm*`,
`dmui-bulk-bar*`, `dmui-result-list*`), written as plain rules.

``$name`` stands for ``var(--dmui-name)``. Every colour, space, radius and
shadow resolves through a token, so dark mode and a host's overrides follow.
Compact for a mouse, 44px (2.75rem) for touch. No fixed words, no inline style.

Private to the build. U2's owner adds ``actions_css(TOKEN_PREFIX)`` to
``render_stylesheet`` in ``build.py`` (see ``action_parts.REGISTRATION``).
"""

from __future__ import annotations

import re
from typing import Final

_BASE: Final[str] = """
.dmui-action-bar { display: flex; flex-wrap: wrap; align-items: center; gap: $space-xs; }
.dmui-action__form { display: contents; margin: 0; }
.dmui-action-section { border: 1px solid $border-default; border-radius: $radius-md; background: $surface-primary; }
.dmui-action-section__title { display: flex; align-items: center; justify-content: space-between; min-block-size: 2.25rem; padding: 0 $space-sm; border-radius: $radius-md; color: $text-primary; font-size: $font-size-sm; font-weight: $font-weight-medium; cursor: pointer; list-style: none; }
.dmui-action-section__title::-webkit-details-marker { display: none; }
.dmui-action-section__title::after { content: ""; flex: none; inline-size: 0.5rem; block-size: 0.5rem; border: solid currentColor; border-width: 0 2px 2px 0; transform: rotate(-45deg); }
.dmui-action-section[open] > .dmui-action-section__title::after { transform: rotate(45deg); }
.dmui-action-section__title:hover { background: $surface-secondary; }
.dmui-action-section__body { display: grid; gap: $space-sm; padding: $space-sm; border-block-start: 1px solid $border-subtle; }
.dmui-action-section__body > * { min-inline-size: 0; }
.dmui-action--neutral { border-color: $border-default; background: $surface-primary; color: $text-primary; }
.dmui-action--neutral:hover { background: $surface-secondary; }
.dmui-action--positive { border-color: transparent; background: $action-primary-default; color: $action-primary-on; }
.dmui-action--positive:hover { background: $action-primary-hover; }
.dmui-action--negative { border-color: transparent; background: $action-destructive-default; color: $action-destructive-on; }
.dmui-action--negative:hover { background: $action-destructive-hover; }
.dmui-action--warning { border-color: $status-warning-border; background: $status-warning-surface; color: $status-warning-foreground; }
.dmui-action--info { border-color: $status-info-border; background: $status-info-surface; color: $status-info-foreground; }
.dmui-action:disabled, .dmui-action[aria-disabled="true"], .dmui-action[aria-busy="true"] { border-color: $border-subtle; background: $surface-secondary; color: $text-muted; cursor: not-allowed; }

.dmui-row-menu { position: relative; display: inline-block; }
.dmui-row-menu__summary { display: inline-flex; align-items: center; justify-content: center; inline-size: 2rem; block-size: 2rem; border: 1px solid transparent; border-radius: $radius-md; color: $text-secondary; cursor: pointer; list-style: none; }
.dmui-row-menu__summary::-webkit-details-marker { display: none; }
.dmui-row-menu__summary:hover, .dmui-row-menu[open] > .dmui-row-menu__summary { border-color: $border-default; background: $surface-secondary; color: $text-primary; }
.dmui-row-menu__dots { inline-size: 0.25rem; block-size: 0.25rem; border-radius: $radius-full; background: currentColor; box-shadow: 0 -0.4rem 0 currentColor, 0 0.4rem 0 currentColor; }
.dmui-row-menu__list { position: absolute; inset-inline-end: 0; z-index: 20; display: grid; gap: $space-3xs; min-inline-size: 11rem; margin-block-start: $space-3xs; padding: $space-3xs; border: 1px solid $border-default; border-radius: $radius-lg; background: $surface-elevated; box-shadow: $shadow-md; }
.dmui-row-menu__item { display: flex; align-items: center; justify-content: flex-start; inline-size: 100%; box-sizing: border-box; min-block-size: 2rem; padding: 0 $space-xs; border: 0; border-radius: $radius-md; background: transparent; color: $text-primary; font-family: $font-body; font-size: $font-size-sm; text-align: start; text-decoration: none; cursor: pointer; }
.dmui-row-menu__item:hover { background: $surface-secondary; }
.dmui-row-menu__item.dmui-action--negative { background: transparent; color: $status-negative-foreground; }
.dmui-row-menu__item.dmui-action--negative:hover { background: $status-negative-surface; }
.dmui-row-menu__item:disabled, .dmui-row-menu__item[aria-disabled="true"] { background: transparent; color: $text-muted; }

.dmui-confirm { text-align: start; inline-size: min(28rem, calc(100vw - 2 * $space-md)); max-inline-size: 100%; padding: 0; border: 1px solid $border-default; border-radius: $radius-lg; background: $surface-elevated; color: $text-primary; font-family: $font-body; font-size: $font-size-sm; box-shadow: $shadow-lg; }
.dmui-confirm::backdrop { background: color-mix(in srgb, $surface-overlay 40%, transparent); }
.dmui-confirm--page { margin-inline: auto; box-shadow: none; }
.dmui-confirm__form { display: grid; gap: $space-xs; padding: $space-md; }
.dmui-confirm__title { margin: 0; font-family: $font-display; font-size: $font-size-base; font-weight: $font-weight-semibold; }
.dmui-confirm__subject { margin: 0; font-weight: $font-weight-medium; overflow-wrap: anywhere; }
.dmui-confirm__effect { margin: 0; color: $text-secondary; }
.dmui-confirm__count { margin: 0; color: $text-secondary; font-variant-numeric: tabular-nums; }
.dmui-confirm__fields { display: grid; gap: $space-xs; }
.dmui-confirm__footer { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: $space-xs; padding-block-start: $space-xs; }

.dmui-bulk-bar { display: flex; flex-wrap: wrap; align-items: center; gap: $space-xs $space-sm; padding: $space-xs $space-sm; border: 1px solid $border-default; border-radius: $radius-lg; background: $surface-secondary; }
.dmui-table-wrap:has(.dmui-row-menu[open]) { min-block-size: 13rem; }
@media (min-width: 40rem) {
  .dmui-table-wrap:not(.dmui-table-wrap--cards) .dmui-table__row:nth-last-child(-n+3):nth-child(n+5) .dmui-row-menu__list { inset-block-end: 100%; margin-block: 0 $space-3xs; }
}
.dmui-bulk-bar { position: sticky; inset-block-end: $space-xs; z-index: 15; box-shadow: $shadow-md; }
html:has(.dmui-bulk-bar:not([hidden])) { scroll-padding-block-end: 5rem; }
.dmui-table-wrap--cards .dmui-table__row:has(.dmui-row-menu) { padding-inline-end: 4.5rem; }
.dmui-table-wrap--cards .dmui-table__row td:has(> .dmui-row-menu) { position: absolute; inset-block-start: 0.125rem; inset-inline-end: 2.5rem; padding: 0; }
.dmui-table-wrap--cards .dmui-table__row:not(:has(.dmui-table__select)) td:has(> .dmui-row-menu) { inset-inline-end: $space-3xs; }
.dmui-bulk-bar[hidden] { display: none; }
.dmui-bulk-bar__count { margin: 0; color: $text-primary; font-size: $font-size-sm; font-weight: $font-weight-medium; font-variant-numeric: tabular-nums; }
.dmui-bulk-bar__actions { display: flex; flex-wrap: wrap; gap: $space-xs; margin-inline-start: auto; }

.dmui-result-list { display: grid; gap: $space-xs; }
.dmui-result-list__summary { margin: 0; color: $text-primary; font-weight: $font-weight-medium; font-variant-numeric: tabular-nums; }
.dmui-result-list__items { display: grid; margin: 0; padding: 0; list-style: none; }
.dmui-result-list__item { display: flex; flex-wrap: wrap; align-items: center; gap: $space-2xs $space-sm; padding: $space-2xs 0; border-block-end: 1px solid $border-subtle; font-size: $font-size-sm; }
.dmui-result-list__label { flex: 1 1 10rem; min-inline-size: 0; overflow-wrap: anywhere; }
.dmui-result-list__reason { flex: 1 1 100%; color: $text-secondary; }

@media (pointer: coarse) {
  .dmui-action, .dmui-row-menu__item, .dmui-confirm .dmui-button { min-block-size: 2.75rem; }
  .dmui-row-menu__summary { inline-size: 2.75rem; block-size: 2.75rem; }
}
@media (max-width: 39.999rem) {
  .dmui-action-bar, .dmui-bulk-bar__actions { inline-size: 100%; }
  .dmui-action-bar > .dmui-button, .dmui-bulk-bar__actions > .dmui-button { flex: 1 1 8rem; }
  .dmui-confirm:not(.dmui-confirm--page) { inline-size: 100vw; max-inline-size: 100vw; margin-block-end: 0; border-end-start-radius: 0; border-end-end-radius: 0; }
  .dmui-confirm__footer > * { flex: 1 1 8rem; }
  .dmui-table-wrap:not(.dmui-table-wrap--rows) .dmui-table__row:has(.dmui-row-menu) { padding-inline-end: 5.5rem; }
  .dmui-table-wrap:not(.dmui-table-wrap--rows) .dmui-table__row td:has(> .dmui-row-menu) { position: absolute; inset-block-start: 0; inset-inline-end: 2.75rem; padding: 0; }
  .dmui-table-wrap:not(.dmui-table-wrap--rows) .dmui-table__row:not(:has(.dmui-table__select)) td:has(> .dmui-row-menu) { inset-inline-end: $space-3xs; }
  .dmui-row-menu__list { position: fixed; inset-inline: $space-xs; inset-block-end: $space-xs; min-inline-size: 0; }
}
"""

_TOKEN = re.compile(r"\$([a-z][a-z0-9-]*)")


def actions_css(token_prefix: str) -> str:
    """The rules above with each ``$name`` resolved to ``var(<prefix>name)``."""
    return _TOKEN.sub(lambda m: f"var({token_prefix}{m.group(1)})", _BASE).strip("\n")
