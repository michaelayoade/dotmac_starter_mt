# ruff: noqa: E501
"""Styles for figures and sections (`dmui-figure*`, `dmui-section-card*`, `dmui-layout-grid*`)."""

from __future__ import annotations

import re
from typing import Final

_BASE: Final[str] = """
.dmui-layout-grid { display: grid; gap: $space-sm; }
.dmui-layout-grid > * { min-inline-size: 0; }
.dmui-layout-grid--small { grid-template-columns: repeat(auto-fit, minmax(min(100%, 11rem), 1fr)); }
.dmui-layout-grid--large { grid-template-columns: repeat(auto-fit, minmax(min(100%, 17rem), 1fr)); }
.dmui-layout-grid--form { grid-template-columns: minmax(0, 1fr); align-items: start; }
@media (min-width: 40rem) { .dmui-layout-grid--form { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
.dmui-layout-grid--aside { grid-template-columns: minmax(0, 1fr); }
.dmui-section-card { display: grid; gap: $space-xs; padding: $space-sm; border: 1px solid $border-subtle; border-radius: $radius-lg; background: $surface-primary; }
.dmui-section-card__heading { margin: 0; font-family: $font-display; font-size: $font-size-base; font-weight: $font-weight-semibold; }
.dmui-section-card__heading-link { color: $text-primary; text-decoration: none; }
.dmui-section-card__heading-link:hover { text-decoration: underline; }
.dmui-section-card__body { display: grid; gap: $space-sm; min-inline-size: 0; }
.dmui-section-card__link { color: $action-primary-default; font-size: $font-size-sm; }
.dmui-figure-home { display: grid; gap: $space-sm; }
.dmui-figure { position: relative; display: grid; gap: $space-3xs; padding: $space-xs $space-sm; border: 1px solid $border-subtle; border-radius: $radius-md; background: $surface-secondary; }
.dmui-figure--live, .dmui-figure--period { border-style: solid; }
.dmui-figure--unavailable { border-style: dashed; }
.dmui-figure:hover { border-color: $border-default; }
.dmui-figure__label { margin: 0; color: $text-secondary; font-size: $font-size-sm; font-weight: $font-weight-medium; }
.dmui-figure__link { color: inherit; text-decoration: none; }
.dmui-figure__link::after { content: ""; position: absolute; inset: 0; }
.dmui-figure__link:hover { text-decoration: underline; }
.dmui-figure__value { margin: 0; color: $text-primary; font-family: $font-display; font-size: $font-size-lg; font-weight: $font-weight-semibold; font-variant-numeric: tabular-nums; line-height: $line-height-tight; }
.dmui-figure__note { margin: 0; color: $text-muted; font-size: $font-size-xs; }
.dmui-figure__state { margin: 0; color: $status-warning-foreground; font-size: $font-size-sm; font-weight: $font-weight-medium; }
.dmui-figure__retry { position: relative; z-index: 1; color: $action-primary-default; font-size: $font-size-sm; }
.dmui-levels { display: grid; gap: $space-md; }
.dmui-level { display: grid; gap: $space-xs; }
.dmui-level__heading { margin: 0; color: $text-secondary; font-size: $font-size-sm; font-weight: $font-weight-semibold; }
.dmui-level__grid { display: grid; gap: $space-xs; grid-template-columns: repeat(auto-fit, minmax(min(100%, 11rem), 1fr)); }
.dmui-level__grid > * { min-inline-size: 0; }
.dmui-level__fill { display: grid; }
.dmui-level--normal .dmui-level__heading { color: $text-primary; }
.dmui-level--strong .dmui-level__heading { color: $status-negative-foreground; }
.dmui-level--strong .dmui-figure { border-color: $status-negative-border; border-inline-start: 0.25rem solid $status-negative-indicator; background: $status-negative-surface; }
.dmui-level--strong .dmui-figure__value { font-size: $font-size-2xl; color: $status-negative-foreground; }
.dmui-level--strong .dmui-figure--zero { border-color: $border-subtle; border-inline-start-width: 1px; background: $surface-secondary; }
.dmui-level--strong .dmui-figure--zero .dmui-figure__value { font-size: $font-size-lg; color: $text-muted; font-weight: $font-weight-medium; }
.dmui-level--strong .dmui-figure--unavailable { background: $surface-secondary; border-inline-start-width: 1px; }
.dmui-level--compact .dmui-level__grid { grid-template-columns: repeat(auto-fit, minmax(min(100%, 8rem), 1fr)); gap: $space-2xs; }
.dmui-level--compact .dmui-figure { padding: $space-2xs $space-xs; }
.dmui-level--compact .dmui-figure__value { font-size: $font-size-base; }
@media (max-width: 39.999rem) {
  .dmui-level__grid, .dmui-level--compact .dmui-level__grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .dmui-level__grid { grid-auto-flow: dense; }
  .dmui-level__grid > .dmui-figure--period, .dmui-level__grid > .dmui-level__fill { grid-column: 1 / -1; }
}
@media (min-width: 64rem) {
  .dmui-figure-home { grid-template-columns: repeat(2, minmax(0, 1fr)); align-items: start; }
}
@media (pointer: coarse) {
  .dmui-figure__retry { display: inline-flex; align-items: center; min-block-size: 2.75rem; }
}
.dmui-bars { display: grid; gap: $space-sm; margin: 0; padding: $space-lg; list-style: none; }
.dmui-bar { display: grid; grid-template-columns: minmax(6rem, 1fr) 2fr auto; align-items: center; gap: $space-sm; }
.dmui-bar__label { min-inline-size: 0; overflow-wrap: anywhere; }
.dmui-bar__track { inline-size: 100%; block-size: 0.5rem; }
.dmui-bar--negative .dmui-bar__track { opacity: 0.5; }
.dmui-bar__value { text-align: end; white-space: nowrap; }
"""

_TOKEN = re.compile(r"\$([a-z][a-z0-9-]*)")


def figures_css(token_prefix: str) -> str:
    """The rules above with each ``$name`` resolved to ``var(<prefix>name)``."""
    return _TOKEN.sub(lambda m: f"var({token_prefix}{m.group(1)})", _BASE).strip("\n")
