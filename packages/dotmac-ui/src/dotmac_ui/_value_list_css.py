# ruff: noqa: E501
"""Styles for the value list (`dmui-value-list*`), written as plain rules.

``$name`` stands for ``var(--dmui-name)``. Private to the build; U2's owner adds
``value_list_css(TOKEN_PREFIX)`` to ``render_stylesheet`` (see
``value_list.REGISTRATION``).
"""

from __future__ import annotations

import re
from typing import Final

_BASE: Final[str] = """
.dmui-value-list { display: grid; gap: $space-xs; }
.dmui-value-list__rows { display: grid; gap: $space-xs; margin: 0; padding: 0; list-style: none; }
.dmui-value-list__row { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 8rem), 1fr)); min-inline-size: 0; align-items: end; gap: $space-xs $space-sm; padding: $space-xs $space-sm; border: 1px solid $border-subtle; border-radius: $radius-lg; background: $surface-primary; }
.dmui-value-list__meaning { align-self: center; color: $text-secondary; font-size: $font-size-sm; overflow-wrap: anywhere; }
.dmui-value-list__label { color: $text-muted; }
.dmui-value-list__order { max-inline-size: 6rem; font-variant-numeric: tabular-nums; }
.dmui-value-list__required { color: $text-muted; font-size: $font-size-xs; }
.dmui-value-list__row .dmui-field { max-inline-size: none; }
.dmui-value-list__row .dmui-field__error { grid-column: 1 / -1; }
.dmui-value-list__row > .dmui-field__error { grid-column: 1 / -1; }
.dmui-value-list__move { display: inline-flex; gap: $space-3xs; }
.dmui-value-list__move-button { display: inline-flex; align-items: center; justify-content: center; min-inline-size: 2rem; min-block-size: 2rem; border: 1px solid $border-default; border-radius: $radius-md; background: $surface-primary; color: $text-primary; cursor: pointer; font-size: $font-size-sm; }
.dmui-value-list__move-button:hover { background: $surface-secondary; }
.dmui-value-list__move-button:disabled { color: $text-muted; cursor: not-allowed; }
@media (pointer: coarse) {
  .dmui-value-list__move-button { min-inline-size: 2.75rem; min-block-size: 2.75rem; }
}
@media (max-width: 47.999rem) {
  .dmui-value-list__row { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
  .dmui-value-list__meaning { grid-column: 1 / -1; }
}
"""

_TOKEN = re.compile(r"\$([a-z][a-z0-9-]*)")


def value_list_css(token_prefix: str) -> str:
    """The rules above with each ``$name`` resolved to ``var(<prefix>name)``."""
    return _TOKEN.sub(lambda m: f"var({token_prefix}{m.group(1)})", _BASE).strip("\n")
