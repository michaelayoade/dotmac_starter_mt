# ruff: noqa: E501
"""Styles for the form parts (`dmui-steps*`, `dmui-step*`, `dmui-repeat*`, `dmui-date-range*`,
`dmui-condition`), plain rules.

``$name`` stands for ``var(--dmui-name)``. Tokens only; nothing animates. Private
to the build; U2's owner adds ``form_parts_css(TOKEN_PREFIX)`` (see
``form_parts.REGISTRATION``).
"""

from __future__ import annotations

import re
from typing import Final

_BASE: Final[str] = """
.dmui-steps { display: flex; flex-wrap: wrap; gap: $space-xs $space-sm; margin: 0; padding: 0; list-style: none; font-family: $font-body; font-size: $font-size-sm; }
.dmui-step { display: inline-flex; align-items: center; gap: $space-2xs; color: $text-secondary; }
.dmui-step__number { display: inline-flex; align-items: center; justify-content: center; inline-size: 1.5rem; block-size: 1.5rem; border: 1px solid $border-strong; border-radius: $radius-full; font-variant-numeric: tabular-nums; }
.dmui-step--done .dmui-step__number { border-color: transparent; background: $status-positive-indicator; color: $surface-primary; }
.dmui-step--current { color: $text-primary; font-weight: $font-weight-semibold; }
.dmui-step--current .dmui-step__number { border-width: 2px; border-color: $action-primary-default; }
.dmui-step--upcoming { color: $text-muted; }
.dmui-step__label { overflow-wrap: anywhere; }
.dmui-step__link { color: inherit; text-decoration: underline; }
.dmui-step__state { position: absolute; inline-size: 1px; block-size: 1px; margin: -1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }

.dmui-field__error:empty { display: none; }
.dmui-shown-when { display: grid; gap: inherit; }
.dmui-shown-when[hidden] { display: none; }
.dmui-edit-beside { container-type: inline-size; }
.dmui-edit-beside__inner { display: grid; gap: $space-sm; }
.dmui-edit-beside__fields { display: grid; gap: $space-sm; align-content: start; min-inline-size: 0; }
.dmui-edit-beside__fields :is(input, select, textarea) { scroll-margin-block: 12rem 2rem; }
.dmui-edit-beside__preview { order: -1; position: sticky; inset-block-start: 4rem; z-index: 5; align-self: start; padding: $space-xs $space-sm; border: 1px solid $border-default; border-radius: $radius-md; background: $surface-secondary; box-shadow: $shadow-md; }
@container (min-width: 27rem) {
  .dmui-edit-beside__inner { grid-template-columns: minmax(0, 1fr) minmax(11rem, 14rem); }
  .dmui-edit-beside__preview { order: 0; border-color: $border-subtle; box-shadow: none; }
}
dialog .dmui-edit-beside__preview { inset-block-start: 0; }
.dmui-change-preview { display: grid; gap: $space-2xs; margin: 0; font-size: $font-size-sm; }
.dmui-change-preview__row { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 0 $space-xs; }
.dmui-change-preview__term { color: $text-secondary; }
.dmui-change-preview__value { margin: 0; overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
.dmui-change-preview__row--new .dmui-change-preview__value { font-weight: $font-weight-semibold; }

.dmui-repeat { display: grid; gap: $space-xs; }
.dmui-match { display: grid; gap: $space-xs; margin: 0; padding: 0; list-style: none; }
.dmui-match__pair { display: flex; flex-wrap: wrap; align-items: flex-end; gap: $space-xs; padding: $space-xs; border: 1px solid $border-subtle; border-radius: $radius-md; }
.dmui-match__name { flex: 0 1 14rem; align-self: center; min-inline-size: 0; overflow-wrap: anywhere; }
.dmui-match__pair > .dmui-field { flex: 0 1 24rem; min-inline-size: min(100%, 18rem); }
@media (max-width: 40rem) { .dmui-match__pair { flex-direction: column; align-items: stretch; } .dmui-match__name, .dmui-match__pair > .dmui-field { flex: none; align-self: stretch; } }
.dmui-repeat__rows { display: grid; gap: $space-xs; margin: 0; padding: 0; list-style: none; }
.dmui-repeat__row { display: flex; flex-wrap: wrap; align-items: flex-end; gap: $space-xs; padding: $space-xs; border: 1px solid $border-subtle; border-radius: $radius-md; }
.dmui-repeat__row > :first-child { flex: 1 1 14rem; min-inline-size: 0; }
.dmui-repeat--numbered > .dmui-repeat__rows { counter-reset: dmui-repeat-row; }
.dmui-repeat--numbered > .dmui-repeat__rows > .dmui-repeat__row::before { counter-increment: dmui-repeat-row; content: counter(dmui-repeat-row); align-self: center; min-inline-size: 1.5rem; color: $text-secondary; font-variant-numeric: tabular-nums; }
.dmui-repeat__fields { display: flex; flex-wrap: wrap; align-items: flex-end; gap: $space-xs; }
.dmui-repeat__fields > .dmui-field__error { flex-basis: 100%; margin: 0; }
.dmui-repeat__fields > .dmui-disclosure { flex: 1 1 10rem; min-inline-size: 0; }
.dmui-repeat__fields > .dmui-disclosure[open] { flex-basis: 100%; }
.dmui-disclosure__title { padding-block: $space-2xs; cursor: pointer; overflow-wrap: anywhere; }
.dmui-disclosure__note { color: $text-secondary; font-size: $font-size-sm; }
.dmui-disclosure__body { display: grid; grid-template-columns: repeat(auto-fill, minmax(12rem, 1fr)); align-items: end; gap: $space-xs; padding-block-start: $space-xs; }
.dmui-repeat__controls { display: inline-flex; gap: $space-2xs; }
.dmui-repeat__status { position: absolute; inline-size: 1px; block-size: 1px; margin: -1px; padding: 0; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
.dmui-repeat [data-repeat-add][hidden], .dmui-repeat__controls > [hidden] { display: none; }

.dmui-date-range { margin: 0; padding: 0; border: 0; min-inline-size: 0; }
.dmui-date-range__label { padding: 0; color: $text-secondary; font-size: $font-size-sm; font-weight: $font-weight-medium; }
.dmui-date-range__fields { display: flex; flex-wrap: wrap; gap: $space-xs; }
.dmui-condition { display: flex; flex-wrap: wrap; gap: $space-xs; }
.dmui-condition > * { flex: 1 1 10rem; min-inline-size: 0; }

@media (pointer: coarse) {
  .dmui-repeat .dmui-button { min-block-size: 2.75rem; min-inline-size: 2.75rem; }
}
@media (max-width: 39.999rem) {
  .dmui-steps { flex-direction: column; }
  .dmui-repeat__row { align-items: stretch; }
  .dmui-repeat__controls { inline-size: 100%; }
  .dmui-repeat__controls > .dmui-button { flex: 1 1 auto; }
  .dmui-date-range__fields > * { flex: 1 1 100%; }
}
"""

_TOKEN = re.compile(r"\$([a-z][a-z0-9-]*)")


def form_parts_css(token_prefix: str) -> str:
    """The rules above with each ``$name`` resolved to ``var(<prefix>name)``."""
    return _TOKEN.sub(lambda m: f"var({token_prefix}{m.group(1)})", _BASE).strip("\n")
