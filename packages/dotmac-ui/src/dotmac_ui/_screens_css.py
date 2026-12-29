# ruff: noqa: E501
"""Styles for the shared screen parts (`dmui-*`), written as plain rules.

``$name`` stands for ``var(--dmui-name)``: every colour, space and radius
resolves through a token, so a host that overrides the tokens re-themes the
screens and dark mode follows. Sizes: compact for a mouse, 44px (2.75rem)
for touch (``pointer: coarse``). Focus is drawn by the base ``:focus-visible``
rule; controls add a border change on top, never remove it.

Private to the build; consumers reference the compiled stylesheet only.
"""

from __future__ import annotations

import re
from typing import Final

_BASE: Final[str] = """
.dmui-button {
  display: inline-flex; align-items: center; justify-content: center; gap: $space-2xs;
  min-block-size: 2rem; padding: 0 $space-sm; border: 1px solid $border-default;
  border-radius: $radius-md; background: $surface-primary; color: $text-primary;
  font-family: $font-body; font-size: $font-size-sm; font-weight: $font-weight-medium;
  line-height: $line-height-tight; text-decoration: none; cursor: pointer;
}
.dmui-button:hover { background: $surface-secondary; }
.dmui-button--primary { border-color: transparent; background: $action-primary-default; color: $action-primary-on; }
.dmui-button--primary:hover { background: $action-primary-hover; }
.dmui-button--primary:active { background: $action-primary-pressed; }

.dmui-page-frame { display: grid; gap: $space-sm; }
.dmui-page-frame__back { color: $text-secondary; font-size: $font-size-sm; text-decoration: none; }
.dmui-page-frame__back:hover { color: $text-primary; text-decoration: underline; }
.dmui-page-frame__header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: $space-sm; }
.dmui-page-frame__title { margin: 0; color: $text-primary; font-family: $font-display; font-size: $font-size-lg; font-weight: $font-weight-semibold; line-height: $line-height-tight; }
.dmui-page-frame__title--quiet { position: absolute; inline-size: 1px; block-size: 1px; margin: -1px; padding: 0; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
.dmui-page-frame__count { color: $text-secondary; font-size: $font-size-sm; }
.dmui-page-frame__badges { display: inline-flex; flex-wrap: wrap; gap: $space-2xs; }
.dmui-page-frame__actions { display: flex; flex-wrap: wrap; gap: $space-xs; margin-inline-start: auto; }
.dmui-page-frame__body { display: grid; gap: $space-sm; min-inline-size: 0; }

.dmui-entity-link { color: $action-primary-default; font-weight: $font-weight-medium; text-decoration: none; }
a.dmui-entity-link:hover { text-decoration: underline; }
.dmui-entity-link--plain { color: $text-primary; font-weight: inherit; }

.dmui-relations { display: grid; gap: $space-2xs; margin: 0; padding: 0; list-style: none; }
.dmui-relations__row { display: flex; flex-wrap: wrap; align-items: center; gap: $space-xs; padding: $space-2xs 0; border-block-end: 1px solid $border-subtle; font-size: $font-size-sm; }
.dmui-relations__label { color: $text-primary; font-weight: $font-weight-medium; }
.dmui-relations__count { color: $text-secondary; font-variant-numeric: tabular-nums; }
.dmui-relations__record { color: $text-secondary; }

.dmui-table-wrap { overflow-x: auto; border: 1px solid $border-subtle; border-radius: $radius-lg; background: $surface-primary; }
.dmui-table { inline-size: 100%; border-collapse: collapse; color: $text-primary; font-family: $font-body; font-size: $font-size-sm; }
.dmui-table__head { background: $surface-secondary; }
.dmui-table__heading { padding: $space-xs $space-sm; border-block-end: 1px solid $border-default; color: $text-secondary; font-size: $font-size-xs; font-weight: $font-weight-semibold; text-align: start; white-space: nowrap; }
.dmui-table__cell--end { text-align: end; }
.dmui-table__sort { display: inline-flex; align-items: center; min-block-size: 1.5rem; color: inherit; text-decoration: none; }
.dmui-table__sort:hover { color: $text-primary; text-decoration: underline; }
.dmui-table__sort--active { color: $text-primary; }
.dmui-table__row td { block-size: 2.75rem; padding: 0 $space-sm; border-block-end: 1px solid $border-subtle; vertical-align: middle; }
.dmui-table__cell { overflow-wrap: break-word; }
.dmui-table__cell--nowrap { white-space: nowrap; }
.dmui-workspace-menu__group--active { border-radius: $radius-md; }
td.dmui-table__cell--end { text-align: end; font-variant-numeric: tabular-nums; }
.dmui-table__cell--title { font-weight: $font-weight-medium; }
.dmui-table__row:hover { background: $surface-secondary; }

.dmui-pagination { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: $space-sm; font-size: $font-size-sm; }
.dmui-pagination__summary { margin: 0; color: $text-secondary; font-variant-numeric: tabular-nums; }
.dmui-pagination__pages { display: flex; flex-wrap: wrap; align-items: center; gap: $space-3xs; }
.dmui-pagination__page { display: inline-flex; align-items: center; justify-content: center; min-block-size: 2rem; min-inline-size: 2rem; padding: 0 $space-xs; border: 1px solid $border-default; border-radius: $radius-md; background: $surface-primary; color: $text-primary; text-decoration: none; }
a.dmui-pagination__page:hover { background: $surface-secondary; }
.dmui-pagination__page--current { border-color: transparent; background: $action-primary-default; color: $action-primary-on; font-weight: $font-weight-semibold; }
.dmui-pagination__page--disabled { color: $text-muted; background: $surface-secondary; }
.dmui-pagination__gap { color: $text-muted; padding: 0 $space-3xs; }

.dmui-filter-form { display: grid; gap: $space-xs; padding: $space-sm; border: 1px solid $border-subtle; border-radius: $radius-lg; background: $surface-primary; }
.dmui-filter-form__form { display: flex; flex-wrap: wrap; align-items: flex-end; gap: $space-xs; }
.dmui-filter-form__field { display: grid; gap: $space-3xs; min-inline-size: 8rem; }
.dmui-filter-form__field--query { flex: 1 1 14rem; }
.dmui-filter-form__label { color: $text-secondary; font-size: $font-size-xs; font-weight: $font-weight-medium; }
.dmui-filter-form__control { min-block-size: 2rem; padding: 0 $space-xs; border: 1px solid $border-default; border-radius: $radius-md; background: $surface-primary; color: $text-primary; font-family: $font-body; font-size: $font-size-sm; }
.dmui-filter-form__control:focus { border-color: $border-focus; }
.dmui-filter-form__check { display: inline-flex; align-items: center; gap: $space-2xs; min-block-size: 2rem; color: $text-primary; font-size: $font-size-sm; }
.dmui-filter-form__box { inline-size: 1rem; block-size: 1rem; accent-color: $action-primary-default; }
.dmui-filter-form__actions { display: flex; flex-wrap: wrap; gap: $space-xs; }
.dmui-filter-form__more { flex: 1 0 100%; }
.dmui-filter-form__summary { display: inline-flex; align-items: center; min-block-size: 2rem; color: $text-secondary; font-size: $font-size-sm; cursor: pointer; }
.dmui-filter-form__row { display: flex; flex-wrap: wrap; align-items: flex-end; gap: $space-xs; padding-block-start: $space-xs; }
.dmui-filter-form__chips { display: flex; flex-wrap: wrap; gap: $space-2xs; }
.dmui-filter-form__chip { display: inline-flex; align-items: center; gap: $space-2xs; min-block-size: 1.5rem; padding: 0 $space-xs; border-radius: $radius-full; background: $surface-tertiary; color: $text-primary; font-size: $font-size-xs; text-decoration: none; }
.dmui-filter-form__chip-remove { color: inherit; text-decoration: none; padding-inline: $space-3xs; }
.dmui-filter-form__chip:hover { background: $surface-secondary; }

.dmui-field { display: grid; gap: $space-3xs; max-inline-size: 28rem; }
.dmui-field:has(textarea) { max-inline-size: 44rem; }
.dmui-field__label { color: $text-secondary; font-size: $font-size-sm; font-weight: $font-weight-medium; }
.dmui-field__control { inline-size: 100%; box-sizing: border-box; min-block-size: 2rem; padding: $space-3xs $space-xs; border: 1px solid $border-default; border-radius: $radius-md; background: $surface-primary; color: $text-primary; font-family: $font-body; font-size: $font-size-sm; }
.dmui-field__control:focus { border-color: $border-focus; }
.dmui-field__control[aria-invalid="true"] { border-color: $status-negative-border; }
.dmui-field__error { margin: 0; color: $status-negative-foreground; font-size: $font-size-sm; }
html:has(.dmui-field__error[id]) { scroll-padding-block-start: 6rem; }
.dmui-field--check { display: block; }
.dmui-field__check { display: inline-flex; align-items: center; gap: $space-xs; min-block-size: 2rem; color: $text-primary; font-size: $font-size-sm; }
.dmui-field__box { inline-size: 1rem; block-size: 1rem; accent-color: $action-primary-default; }
.dmui-form { display: grid; gap: $space-sm; }
.dmui-form-actions { display: flex; flex-wrap: wrap; gap: $space-xs; }
.dmui-form-actions__secondary { order: -1; }
.dmui-form-actions--sticky { position: sticky; inset-block-end: 0; z-index: 5; padding: $space-xs $space-sm; border-block-start: 1px solid $border-subtle; background: $surface-primary; }
html:has(.dmui-form-actions--sticky) { scroll-padding-block-end: 6rem; }

.dmui-quick-view { inline-size: min(34rem, 100vw); block-size: 100dvh; max-block-size: 100dvh; margin: 0 0 0 auto; padding: 0; font-family: $font-body; font-size: $font-size-sm; line-height: $line-height-normal; border: 0; border-inline-start: 1px solid $border-default; background: $surface-elevated; color: $text-primary; box-shadow: $shadow-xl; }
.dmui-quick-view::backdrop { background: color-mix(in srgb, $surface-overlay 30%, transparent); }
.dmui-quick-view [hidden], .dmui-button[hidden] { display: none; }
.dmui-quick-view__header { display: flex; flex-wrap: wrap; align-items: center; gap: $space-xs; padding: $space-sm; border-block-end: 1px solid $border-subtle; }
.dmui-quick-view__status { flex: none; }
.dmui-quick-view__open-icon { display: none; }
@media (max-width: 39.999rem) {
  .dmui-quick-view__open-text { display: none; }
  .dmui-quick-view__open-icon { display: inline; }
  .dmui-quick-view__open { justify-content: center; min-inline-size: 2.75rem; min-block-size: 2.75rem; }
}
.dmui-quick-view__actions { display: flex; flex-wrap: wrap; gap: $space-xs; margin-inline-start: auto; }
.dmui-quick-view__title { flex: 0 1 auto; min-inline-size: 0; margin: 0; font-family: $font-display; font-size: $font-size-base; font-weight: $font-weight-semibold; }
.dmui-quick-view__body { display: grid; gap: $space-sm; padding: $space-sm; font-size: $font-size-sm; }
.dmui-quick-view__facts { display: grid; gap: $space-2xs; margin: 0; }
.dmui-quick-view__fact { display: grid; grid-template-columns: minmax(6rem, 10rem) 1fr; gap: $space-xs; padding: $space-2xs 0; border-block-end: 1px solid $border-subtle; }
.dmui-quick-view__term { color: $text-secondary; }
.dmui-quick-view__value { margin: 0; min-inline-size: 0; overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }

.dmui-workspace-menu { display: grid; gap: $space-xs; font-family: $font-body; font-size: $font-size-sm; }
.dmui-workspace-menu__results { display: grid; gap: $space-3xs; margin: 0; padding: 0; list-style: none; }
.dmui-workspace-menu__result { display: flex; align-items: center; justify-content: space-between; gap: $space-xs; min-block-size: 2rem; padding: 0 $space-xs; border-radius: $radius-md; color: $text-primary; text-decoration: none; }
.dmui-workspace-menu__result:hover { background: $surface-secondary; }
.dmui-workspace-menu__groups { display: grid; gap: $space-3xs; }
.dmui-workspace-menu__group { display: grid; gap: $space-3xs; }
.dmui-workspace-menu__row { display: flex; align-items: center; gap: $space-3xs; }
.dmui-workspace-menu__trigger { display: flex; flex: 1 1 auto; align-items: center; gap: $space-xs; min-block-size: 2rem; min-inline-size: 0; padding: 0 $space-xs; border-radius: $radius-md; color: $text-primary; font-weight: $font-weight-medium; text-decoration: none; }
a.dmui-workspace-menu__trigger:hover { background: $surface-tertiary; }
.dmui-workspace-menu__trigger--active { background: $surface-tertiary; }
.dmui-workspace-menu__icon { flex: none; inline-size: 1.125rem; block-size: 1.125rem; }
.dmui-workspace-menu__label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dmui-workspace-menu__toggle { display: inline-flex; align-items: center; justify-content: center; flex: none; inline-size: 2rem; block-size: 2rem; padding: 0; border: 0; border-radius: $radius-md; background: transparent; color: $text-secondary; cursor: pointer; }
.dmui-workspace-menu__toggle:hover { background: $surface-tertiary; }
.dmui-workspace-menu__chevron { inline-size: 1rem; block-size: 1rem; transition: transform $duration-fast $easing-standard; }
.dmui-workspace-menu__toggle[aria-expanded="true"] .dmui-workspace-menu__chevron { transform: rotate(180deg); }
.dmui-workspace-menu__entries { display: grid; gap: $space-3xs; padding-inline-start: $space-lg; }
.dmui-workspace-menu__entries[hidden], .dmui-workspace-menu__results[hidden], .dmui-workspace-menu__groups[hidden], .dmui-relations[hidden] { display: none; }
.dmui-workspace-menu__entry { display: flex; align-items: center; min-block-size: 2rem; padding: 0 $space-xs; border-inline-start: 2px solid transparent; border-radius: $radius-md; color: $text-secondary; text-decoration: none; }
.dmui-workspace-menu__entry--beneath { margin-inline-start: $space-sm; }
.dmui-workspace-menu__entry:hover { background: $surface-tertiary; color: $text-primary; }
.dmui-workspace-menu__entry--active { border-inline-start-color: $action-primary-default; color: $text-primary; font-weight: $font-weight-semibold; }

.dmui-shell { display: grid; grid-template-columns: 15rem minmax(0, 1fr); min-block-size: 100dvh; margin: 0; background: $surface-background; color: $text-primary; font-family: $font-body; font-size: $font-size-sm; line-height: $line-height-normal; }
body:has(> .dmui-shell), body:has(> .dmui-login) { margin: 0; }
.dmui-shell[data-rail="collapsed"] { grid-template-columns: 3.5rem minmax(0, 1fr); }
.dmui-shell__skip { position: absolute; inset-inline-start: -100vw; z-index: 60; padding: $space-xs $space-sm; border-radius: $radius-md; background: $action-primary-default; color: $action-primary-on; }
.dmui-shell__skip:focus { inset-inline-start: $space-xs; inset-block-start: $space-xs; }
.dmui-shell__sidebar { position: sticky; inset-block-start: 0; block-size: 100dvh; overflow-x: hidden; overflow-y: auto; padding: $space-xs; border-inline-end: 1px solid $border-sidebar; background: $surface-sidebar; color: $text-sidebar; box-sizing: border-box; }
.dmui-shell__body { display: grid; grid-template-rows: auto 1fr; min-inline-size: 0; }
.dmui-shell__body:has(> .dmui-messages) { grid-template-rows: auto auto 1fr; }
.dmui-shell__topbar { position: sticky; inset-block-start: 0; z-index: 20; display: flex; align-items: center; gap: $space-xs; padding: $space-xs $space-sm; border-block-end: 1px solid $border-subtle; background: $surface-primary; }
.dmui-shell__search { display: flex; flex: 1 1 auto; gap: $space-xs; min-inline-size: 0; max-inline-size: 36rem; margin: 0; }
.dmui-shell__search input { flex: 1 1 auto; min-inline-size: 0; min-block-size: 2rem; padding: 0 $space-xs; border: 1px solid $border-default; border-radius: $radius-md; background: $surface-primary; color: $text-primary; font-family: $font-body; font-size: $font-size-sm; }
.dmui-shell__search input:focus { border-color: $border-focus; }
.dmui-shell__signout { margin: 0; }
.dmui-shell__main { min-inline-size: 0; max-inline-size: 100%; padding: $space-md; box-sizing: border-box; overflow-wrap: break-word; }
.dmui-shell__drawer { display: none; }
.dmui-shell__rail { display: inline-flex; }
.dmui-shell__drawer, .dmui-shell__rail { align-items: center; justify-content: center; flex: none; inline-size: 2rem; block-size: 2rem; padding: 0; border: 0; border-radius: $radius-md; background: transparent; color: inherit; cursor: pointer; }
.dmui-shell__drawer:hover { background: $surface-secondary; }
.dmui-shell__rail:hover { background: $surface-sidebar-active; }
.dmui-shell[data-rail="collapsed"] .dmui-shell__rail .dmui-shell__icon { transform: rotate(180deg); }
.dmui-shell__icon { flex: none; inline-size: 1.125rem; block-size: 1.125rem; }
.dmui-shell[data-rail="collapsed"] .dmui-workspace-menu__label, .dmui-shell[data-rail="collapsed"] .dmui-workspace-menu__results { position: absolute; inline-size: 1px; block-size: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
.dmui-shell[data-rail="collapsed"] .dmui-workspace-menu__toggle, .dmui-shell[data-rail="collapsed"] .dmui-workspace-menu__entries { display: none; }
.dmui-shell[data-rail="collapsed"] .dmui-workspace-menu__trigger { justify-content: center; padding: 0; }

.dmui-shell__brandbar { display: flex; align-items: center; justify-content: space-between; gap: $space-xs; min-block-size: 2.5rem; padding: 0 $space-xs; margin-block-end: $space-xs; }
.dmui-shell__brand { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-family: $font-display; font-size: $font-size-base; font-weight: $font-weight-semibold; }
.dmui-shell[data-rail="collapsed"] .dmui-shell__brand { position: absolute; inline-size: 1px; block-size: 1px; overflow: hidden; clip-path: inset(50%); }
.dmui-shell[data-rail="collapsed"] .dmui-shell__brandbar { justify-content: center; padding: 0; }
.dmui-shell__sidebar :focus-visible { outline-color: $text-sidebar; }
.dmui-shell__sidebar .dmui-workspace-menu__trigger { color: $text-sidebar; }
.dmui-shell__sidebar a.dmui-workspace-menu__trigger:hover, .dmui-shell__sidebar .dmui-workspace-menu__trigger--active, .dmui-shell__sidebar .dmui-workspace-menu__toggle:hover { background: $surface-sidebar-active; }
.dmui-shell__sidebar .dmui-workspace-menu__toggle { color: $text-sidebar-muted; }
.dmui-shell__sidebar .dmui-workspace-menu__entry { color: $text-sidebar-muted; }
.dmui-shell__sidebar .dmui-workspace-menu__entry:hover { background: $surface-sidebar-active; color: $text-sidebar; }
.dmui-shell__sidebar .dmui-workspace-menu__entry--active { border-inline-start-color: $text-sidebar; color: $text-sidebar; }
.dmui-shell__sidebar .dmui-workspace-menu__result { color: $text-sidebar; }
.dmui-shell__sidebar .dmui-workspace-menu__result:hover { background: $surface-sidebar-active; }
.dmui-shell__trail { min-inline-size: 0; }
.dmui-shell__trail-list { display: flex; gap: $space-2xs; margin: 0; padding: 0; list-style: none; color: $text-secondary; white-space: nowrap; }
.dmui-shell__trail-list li + li::before { content: "/"; margin-inline-end: $space-2xs; color: $text-muted; }
.dmui-shell__trail-list li:last-child { color: $text-primary; font-weight: $font-weight-medium; }
.dmui-shell__search { position: relative; align-items: center; }
.dmui-shell__search .dmui-shell__icon { position: absolute; inset-inline-start: $space-xs; color: $text-muted; pointer-events: none; }
.dmui-shell__search input { padding-inline-start: 2rem; }
.dmui-shell__search--global input { border-radius: $radius-full; background: $surface-secondary; }
.dmui-shell__user { position: relative; margin-inline-start: auto; }
.dmui-shell__user-summary { display: inline-flex; align-items: center; gap: $space-2xs; min-block-size: 2rem; padding: 0 $space-xs; border-radius: $radius-md; color: $text-primary; font-weight: $font-weight-medium; cursor: pointer; list-style: none; }
.dmui-shell__user-summary::-webkit-details-marker { display: none; }
.dmui-shell__user-summary:hover { background: $surface-secondary; }
.dmui-shell__user-name { max-inline-size: 10rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dmui-shell__user .dmui-shell__signout { position: absolute; inset-inline-end: 0; inset-block-start: 100%; z-index: 30; padding: $space-xs; border: 1px solid $border-default; border-radius: $radius-md; background: $surface-elevated; box-shadow: $shadow-xl; }
.dmui-workspace-home { display: grid; grid-template-columns: repeat(auto-fill, minmax(14rem, 1fr)); gap: $space-sm; }

.dmui-search-group, .dmui-workspace-home__group { display: grid; gap: $space-xs; }
.dmui-workspace-home__group { padding: $space-sm; border: 1px solid $border-subtle; border-radius: $radius-lg; background: $surface-primary; }
.dmui-search-group h2, .dmui-workspace-home__group h2 { margin: 0; color: $text-secondary; font-size: $font-size-sm; font-weight: $font-weight-semibold; }
.dmui-search-group ul, .dmui-workspace-home__group ul { display: grid; gap: $space-2xs; margin: 0; padding: 0; list-style: none; }
.dmui-workspace-home__group a { color: $action-primary-default; text-decoration: none; }
.dmui-workspace-home__group a:hover { text-decoration: underline; }

.dmui-panel { overflow: hidden; border: 1px solid $border-subtle; border-radius: $radius-lg; background: $surface-primary; }
.dmui-panel__title { margin: 0; padding: $space-xs $space-sm; border-block-end: 1px solid $border-subtle; color: $text-primary; font-size: $font-size-sm; font-weight: $font-weight-semibold; }
.dmui-panel__body { display: grid; justify-items: start; gap: $space-xs; padding: $space-sm; }
.dmui-panel__body > .dmui-record-facts, .dmui-panel__body > form, .dmui-panel__body > .dmui-relations, .dmui-panel__body > .dmui-table-wrap { justify-self: stretch; }
.dmui-record-facts { display: grid; margin: 0; }
.dmui-record-facts__row { display: grid; grid-template-columns: minmax(7rem, 12rem) minmax(0, 1fr); gap: $space-xs; padding: $space-2xs 0; border-block-end: 1px solid $border-subtle; }
.dmui-record-facts__row:last-child { border-block-end: 0; }
@media (min-width: 64rem) { .dmui-record-facts--wide { grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: $space-xl; } .dmui-record-facts--wide .dmui-record-facts__row:nth-last-child(2):nth-child(odd) { border-block-end: 0; } }
.dmui-panel__head { display: flex; align-items: center; justify-content: space-between; gap: $space-xs; border-block-end: 1px solid $border-subtle; }
.dmui-panel__head .dmui-panel__title { border-block-end: 0; flex: 1 1 auto; }
.dmui-panel__tools { display: flex; flex-wrap: wrap; gap: $space-xs; padding-inline-end: $space-sm; }
.dmui-panel__body > .dmui-record-history, .dmui-panel__body > .dmui-table-wrap { justify-self: stretch; }
.dmui-record-history { display: grid; margin: 0; padding: 0; list-style: none; }
.dmui-record-history__row { display: grid; grid-template-columns: 11rem 12rem minmax(0, 1fr); align-items: center; gap: $space-xs $space-sm; padding: $space-2xs 0; border-block-end: 1px solid $border-subtle; }
.dmui-record-history__row:last-child { border-block-end: 0; }
.dmui-record-history__when { color: $text-muted; font-variant-numeric: tabular-nums; }
.dmui-record-history__who { font-weight: $font-weight-semibold; }
.dmui-record-history__what { min-inline-size: 0; overflow-wrap: anywhere; }
.dmui-quick-view .dmui-record-history__row { grid-template-columns: minmax(0, 1fr) auto; gap: 0 $space-xs; }
.dmui-quick-view .dmui-record-history__what { grid-column: 1 / -1; }
@media (max-width: 40rem) { .dmui-record-history__row { grid-template-columns: minmax(0, 1fr); gap: 0; } }
.dmui-record-relation { inline-size: 100%; border-collapse: collapse; }
.dmui-record-relation th { padding: $space-2xs $space-xs; color: $text-secondary; font-weight: $font-weight-medium; text-align: start; border-block-end: 1px solid $border-subtle; }
.dmui-record-relation td { padding: $space-2xs $space-xs; border-block-end: 1px solid $border-subtle; }
.dmui-record-relation tr:last-child td { border-block-end: 0; }
.dmui-record-facts__term { color: $text-secondary; }
.dmui-record-facts__value { margin: 0; min-inline-size: 0; overflow-wrap: anywhere; }
.dmui-record-actions { display: flex; flex-wrap: wrap; align-items: flex-end; gap: $space-xs; }
.dmui-record-actions .dmui-field__control { min-inline-size: 10rem; }
.dmui-more { position: relative; }
.dmui-more > summary { list-style: none; cursor: pointer; }
.dmui-more > summary::-webkit-details-marker { display: none; }
.dmui-more__menu { position: absolute; inset-inline-end: 0; z-index: 20; display: grid; min-inline-size: 11rem; margin-block-start: $space-2xs; padding: $space-2xs; border: 1px solid $border-subtle; border-radius: $radius-md; background: $surface-primary; box-shadow: $shadow-md; }
.dmui-more__item { padding: $space-xs $space-sm; border-radius: $radius-md; color: $text-primary; text-decoration: none; }
.dmui-more__item:hover, .dmui-more__item:focus-visible { background: $surface-secondary; }
.dmui-more__item--negative { color: $status-negative-foreground; }
.dmui-record-facts__row--full { grid-column: 1 / -1; }
.dmui-record-note { margin: 0; color: $text-primary; }
.dmui-record-entry { display: grid; gap: $space-3xs; padding: $space-xs 0; border-block-end: 1px solid $border-subtle; }
.dmui-record-entry__head { display: flex; flex-wrap: wrap; gap: $space-xs; }
.dmui-record-entry__who { font-weight: $font-weight-semibold; }
.dmui-record-entry__when { color: $text-muted; font-variant-numeric: tabular-nums; }
.dmui-record-entry__body { overflow-wrap: anywhere; }

.dmui-login { display: grid; place-items: center; min-block-size: 100dvh; padding: $space-md; box-sizing: border-box; background: $surface-background; color: $text-primary; font-family: $font-body; }
.dmui-login__card { display: grid; gap: $space-xs; inline-size: 100%; max-inline-size: 26rem; padding: $space-xl; box-sizing: border-box; border: 1px solid $border-default; border-radius: $radius-xl; background: $surface-elevated; }
.dmui-login__title { margin: 0 0 $space-sm; font-family: $font-display; font-size: $font-size-3xl; text-align: center; }
.dmui-login__error { margin: 0; padding: $space-xs $space-sm; border-radius: $radius-md; background: $status-negative-surface; color: $status-negative-foreground; font-size: $font-size-sm; }
.dmui-login__form { display: grid; gap: $space-xs; }
.dmui-login__label { color: $text-secondary; font-size: $font-size-sm; }
.dmui-login__input { inline-size: 100%; min-block-size: 2.5rem; padding: 0 $space-sm; box-sizing: border-box; border: 1px solid $border-strong; border-radius: $radius-md; background: $surface-primary; color: $text-primary; font: inherit; }
.dmui-login__input:focus { border-color: $border-focus; }
.dmui-login__button { min-block-size: 2.5rem; margin-block-start: $space-xs; border: 0; border-radius: $radius-md; background: $action-primary-default; color: $action-primary-on; font: inherit; font-weight: $font-weight-semibold; cursor: pointer; }
.dmui-login__button:hover { background: $action-primary-hover; }

@media (pointer: coarse) {
  .dmui-button, .dmui-pagination__page, .dmui-filter-form__control, .dmui-filter-form__check, .dmui-filter-form__summary,
  .dmui-field__control, .dmui-field__check, .dmui-shell__search input, .dmui-workspace-menu__trigger,
  .dmui-workspace-menu__entry, .dmui-workspace-menu__result { min-block-size: 2.75rem; }
  .dmui-pagination__page { min-inline-size: 2.75rem; }
  .dmui-workspace-menu__toggle { inline-size: 2.75rem; block-size: 2.75rem; }
  .dmui-table__sort, .dmui-filter-form__chip, .dmui-shell__user-summary, .dmui-login__input, .dmui-login__button { min-block-size: 2.75rem; }
  .dmui-shell__drawer, .dmui-shell__rail { inline-size: 2.75rem; block-size: 2.75rem; }
  .dmui-shell__search input { min-block-size: 2.75rem; }
  .dmui-filter-form__box, .dmui-field__box { inline-size: 1.5rem; block-size: 1.5rem; }
}
@media (max-width: 39.999rem) {
  .dmui-shell { grid-template-columns: minmax(0, 1fr); }
  .dmui-shell[data-rail="collapsed"] { grid-template-columns: minmax(0, 1fr); }
  .dmui-shell__sidebar { position: static; block-size: auto; max-block-size: 50dvh; border-inline-end: 0; border-block-end: 1px solid $border-subtle; }
  .dmui-shell:has([data-nav-drawer]) .dmui-shell__sidebar { position: fixed; inset-block: 0; inset-inline-start: 0; z-index: 50; inline-size: min(18rem, 85vw); max-block-size: none; block-size: 100dvh; transform: translateX(-105%); box-shadow: $shadow-xl; visibility: hidden; }
  .dmui-shell:has([data-nav-drawer]) .dmui-shell__sidebar[data-open="true"] { transform: none; visibility: visible; }
  .dmui-shell__drawer { display: inline-flex; }
  .dmui-shell__trail { display: none; }
  .dmui-shell:has([data-nav-drawer]) .dmui-shell__rail { display: none; }
  .dmui-shell__user-name { display: none; }
  .dmui-table-wrap { overflow: visible; border: 0; background: transparent; }
  .dmui-table, .dmui-table tbody { display: block; }
  .dmui-table__head { position: absolute; inline-size: 1px; block-size: 1px; overflow: hidden; clip-path: inset(50%); }
  .dmui-table__row { display: flex; flex-wrap: wrap; align-items: center; gap: $space-2xs $space-sm; margin-block-end: $space-xs; padding: $space-xs $space-sm; border: 1px solid $border-subtle; border-radius: $radius-lg; background: $surface-primary; }
  .dmui-table__row td { display: block; block-size: auto; padding: 0; border: 0; }
  .dmui-table__cell--title { order: -1; flex: 1 1 100%; white-space: normal; }
  .dmui-table__cell--title .dmui-entity-link { display: inline-block; padding-block: $space-xs; margin-block: calc(-1 * $space-xs); }
  .dmui-table-wrap:not(.dmui-table-wrap--rows) td[data-label]::before { content: attr(data-label); margin-inline-end: $space-2xs; color: $text-secondary; font-size: $font-size-xs; }
  .dmui-record-facts__row { grid-template-columns: 1fr; gap: 0; }
  .dmui-login__card { padding: $space-md; }
  .dmui-shell__topbar { flex-wrap: wrap; }
  .dmui-shell__search { max-inline-size: none; }
  .dmui-shell__main { padding: $space-sm; }
  .dmui-quick-view { inline-size: 100vw; }
  .dmui-quick-view__fact { grid-template-columns: 1fr; }
}
"""

_TOKEN = re.compile(r"\$([a-z][a-z0-9-]*)")


def screens_css(token_prefix: str) -> str:
    """The rules above with each ``$name`` resolved to ``var(<prefix>name)``."""
    return _TOKEN.sub(lambda m: f"var({token_prefix}{m.group(1)})", _BASE).strip("\n")
