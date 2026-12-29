# ruff: noqa: E501
"""Styles for the shared list parts: sort marks, tabs, selection, rows per page,
the Columns panel, table or cards, and the one-line toolbar.

Same conventions as `_screens_css`: ``$name`` resolves through a token, compact
sizes for a mouse and 44px for touch, light and dark through the tokens only.
"""

from __future__ import annotations

import re
from typing import Final

_BASE: Final[str] = """
.dmui-table__mark { display: inline-block; inline-size: 0.8rem; margin-inline-start: $space-3xs; color: $text-muted; font-size: 0.8em; line-height: 1; }
.dmui-table__mark[data-mark="none"]::before { content: "\\2195"; color: $text-secondary; }
.dmui-table__mark[data-mark="asc"]::before { content: "\\25B2"; color: $text-primary; }
.dmui-table__mark[data-mark="desc"]::before { content: "\\25BC"; color: $text-primary; }
.dmui-table__select { inline-size: 2rem; }
th.dmui-table__select, .dmui-table__row td.dmui-table__select { padding-inline: $space-sm; }
.dmui-table__box, .dmui-columns__box { inline-size: 1rem; block-size: 1rem; accent-color: $action-primary-default; }
.dmui-selection-banner { margin: 0; padding: $space-2xs $space-sm; border-radius: $radius-md; background: $surface-secondary; color: $text-primary; font-size: $font-size-sm; }
.dmui-selection-banner__link { color: $action-primary-default; }
.dmui-tabs { display: flex; flex-wrap: nowrap; overflow-x: auto; scrollbar-width: thin; gap: $space-3xs; border-block-end: 1px solid $border-subtle; }
.dmui-tabs-row { display: flex; align-items: center; gap: $space-2xs; }
.dmui-tabs-row > .dmui-tabs { flex: 1; min-inline-size: 0; }
.dmui-tabs__tab { flex: none; white-space: nowrap; display: inline-flex; align-items: center; gap: $space-2xs; min-block-size: 1.75rem; padding: 0 $space-sm; border-block-end: 2px solid transparent; color: $text-secondary; font-size: $font-size-sm; text-decoration: none; }
.dmui-tabs__tab:hover { color: $text-primary; background: $surface-secondary; }
.dmui-tabs__tab--active { border-block-end-color: $action-primary-default; color: $text-primary; font-weight: $font-weight-semibold; }
.dmui-tabs__count { color: $text-muted; font-variant-numeric: tabular-nums; }
.dmui-pagination__sizes { display: flex; align-items: center; gap: $space-3xs; }
.dmui-pagination__sizes-label { color: $text-secondary; margin-inline-end: $space-3xs; }
.dmui-toolbar { display: grid; gap: $space-2xs; }
.dmui-toolbar__line { display: flex; flex-wrap: wrap; align-items: center; gap: $space-xs; }
.dmui-toolbar__form { display: flex; flex: 1 1 18rem; align-items: center; gap: $space-xs; min-inline-size: 0; margin: 0; }
.dmui-toolbar__search { display: flex; flex: 1 1 10rem; min-inline-size: 0; max-inline-size: 28rem; }
.dmui-toolbar__label { position: absolute; inline-size: 1px; block-size: 1px; overflow: hidden; clip-path: inset(50%); }
.dmui-toolbar__search input { inline-size: 100%; }
.dmui-toolbar__field { position: relative; display: flex; flex: 1; min-inline-size: 0; }
.dmui-toolbar__field input { padding-inline-end: 2.75rem; }
.dmui-toolbar__field input::-webkit-search-cancel-button { display: none; }
.dmui-toolbar__clear { position: absolute; inset-block: 0; inset-inline-end: 0; display: grid; place-items: center; min-inline-size: 2.75rem; color: $text-secondary; text-decoration: none; }
.dmui-toolbar__field input:placeholder-shown + .dmui-toolbar__clear { display: none; }
.dmui-toolbar { position: relative; }
.dmui-toolbar__panel { position: static; }
.dmui-toolbar__sheet { box-sizing: border-box; max-inline-size: min(34rem, 100%); max-block-size: min(34rem, calc(100dvh - 9rem)); overflow: auto; }
.dmui-toolbar__sheet .dmui-form-actions { position: sticky; inset-block-end: calc(-1 * $space-sm); z-index: 1; margin-inline: calc(-1 * $space-sm); margin-block-end: calc(-1 * $space-sm); padding: $space-xs $space-sm; border-block-start: 1px solid $border-subtle; background: $surface-primary; }
.dmui-table [data-fit-hidden] { display: none; }
.dmui-toolbar__trigger { list-style: none; }
.dmui-toolbar__trigger::-webkit-details-marker { display: none; }
.dmui-columns .dmui-toolbar__sheet { inset-inline-start: auto; inset-inline-end: 0; min-inline-size: 18rem; }
.dmui-toolbar__filters[data-active="true"] > .dmui-toolbar__trigger { border-color: $action-primary-default; }
.dmui-view-switch__item { text-decoration: none; }
.dmui-toolbar__count { display: inline-flex; align-items: center; justify-content: center; min-inline-size: 1.25rem; padding: 0 $space-3xs; border-radius: $radius-full; background: $action-primary-default; color: $action-primary-on; font-size: $font-size-xs; }
.dmui-toolbar__sheet { position: absolute; inset-inline-start: 0; z-index: 20; display: grid; gap: $space-xs; min-inline-size: 16rem; margin-block-start: $space-3xs; padding: $space-sm; border: 1px solid $border-default; border-radius: $radius-lg; background: $surface-primary; box-shadow: $shadow-xl; }
.dmui-toolbar__chips { display: flex; flex-wrap: wrap; align-items: center; gap: $space-xs; }
.dmui-toolbar__reset { color: $action-primary-default; font-size: $font-size-sm; }
.dmui-columns__list { display: grid; gap: $space-3xs; margin: 0; padding: 0; list-style: none; }
.dmui-columns__item { display: flex; align-items: center; justify-content: space-between; gap: $space-sm; }
.dmui-columns__label { display: inline-flex; align-items: center; gap: $space-xs; color: $text-primary; font-size: $font-size-sm; }
.dmui-columns__move { display: inline-flex; gap: $space-3xs; }
.dmui-columns__step { min-inline-size: 1.75rem; min-block-size: 1.75rem; border: 1px solid $border-default; border-radius: $radius-md; background: $surface-primary; color: $text-primary; cursor: pointer; }
.dmui-columns__step:hover { background: $surface-secondary; }
.dmui-view-switch { display: inline-flex; gap: $space-3xs; }
.dmui-view-switch__item--current { background: $surface-secondary; font-weight: $font-weight-semibold; }
.dmui-table-wrap--cards { overflow: visible; border: 0; background: transparent; }
.dmui-table-wrap--cards .dmui-table, .dmui-table-wrap--cards .dmui-table tbody { display: block; }
.dmui-table-wrap--cards .dmui-table__head { position: absolute; inline-size: 1px; block-size: 1px; overflow: hidden; clip-path: inset(50%); }
.dmui-table-wrap--cards .dmui-table__row { display: flex; flex-wrap: wrap; align-items: center; gap: $space-2xs $space-sm; margin-block-end: $space-xs; padding: $space-xs $space-sm; border: 1px solid $border-subtle; border-radius: $radius-lg; background: $surface-primary; }
.dmui-table-wrap--cards .dmui-table__row td { display: block; block-size: auto; padding: 0; border: 0; }
.dmui-table-wrap--cards td[data-label]::before { content: attr(data-label); margin-inline-end: $space-2xs; color: $text-secondary; font-size: $font-size-xs; }
.dmui-table-wrap--cards .dmui-table__cell--title { order: -1; flex: 1 1 100%; white-space: normal; }
.dmui-table-wrap--cards .dmui-table__row { position: relative; padding-inline-end: 1.75rem; }
.dmui-table-wrap--cards .dmui-table__row td.dmui-table__select { position: absolute; inset-block-start: $space-xs; inset-inline-end: $space-sm; inline-size: auto; padding: 0; }
@media (pointer: coarse) {
  .dmui-tabs__tab, .dmui-columns__step { min-block-size: 2.75rem; min-inline-size: 2.75rem; }
  .dmui-table__box, .dmui-columns__box { inline-size: 1.5rem; block-size: 1.5rem; }
}
@media (min-width: 40rem) {
  .dmui-view-switch__item--wide-current { background: $surface-secondary; font-weight: $font-weight-semibold; }
}
@media (max-width: 39.999rem) {
  .dmui-view-switch__item--narrow-current { background: $surface-secondary; font-weight: $font-weight-semibold; }
  .dmui-table__row { position: relative; padding-inline-end: 1.75rem; }
  .dmui-table__row td:has(> [data-cell-priority="3"]) { display: none; }
  .dmui-table__row td.dmui-table__select { position: absolute; inset-block-start: $space-xs; inset-inline-end: $space-sm; inline-size: auto; padding: 0; }
  .dmui-table__head .dmui-table__select { position: static; }
  .dmui-toolbar__form { flex-basis: 100%; }
  .dmui-toolbar__panel { position: static; }
  .dmui-toolbar__sheet { position: fixed; inset-inline: $space-sm; inset-block-end: $space-sm; max-block-size: 70dvh; overflow: auto; }
  .dmui-table-wrap--rows { overflow-x: auto; border: 1px solid $border-subtle; border-radius: $radius-lg; background: $surface-primary; }
  .dmui-table-wrap--rows .dmui-table { display: table; }
  .dmui-table-wrap--rows .dmui-table tbody { display: table-row-group; }
  .dmui-table-wrap--rows .dmui-table__head { position: static; inline-size: auto; block-size: auto; overflow: visible; clip-path: none; }
  .dmui-table-wrap--rows .dmui-table__row { display: table-row; margin: 0; padding: 0; border: 0; border-radius: 0; background: transparent; }
  .dmui-table-wrap--rows .dmui-table__row td.dmui-table__select { position: static; padding: 0 $space-xs; }
  .dmui-table-wrap--rows .dmui-table__row { position: static; }
  .dmui-table-wrap--rows .dmui-table__row td { display: table-cell; padding: 0 $space-sm; border-block-end: 1px solid $border-subtle; }
}
"""

_TOKEN = re.compile(r"\$([a-z][a-z0-9-]*)")


def lists_css(token_prefix: str) -> str:
    """The rules above with each ``$name`` resolved to ``var(<prefix>name)``."""
    return _TOKEN.sub(lambda m: f"var({token_prefix}{m.group(1)})", _BASE).strip("\n")
