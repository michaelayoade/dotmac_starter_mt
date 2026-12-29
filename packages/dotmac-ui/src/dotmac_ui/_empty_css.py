# ruff: noqa: E501
"""Styles for the list states (`dmui-list-empty*`), written as plain rules.

``$name`` stands for ``var(--dmui-name)``; every colour, space and radius resolves
through a token, so dark mode follows. No fixed words, no inline style.
Private to the build; U2's owner adds ``empty_css(TOKEN_PREFIX)`` (see
``empty_parts.REGISTRATION``).
"""

from __future__ import annotations

import re
from typing import Final

_BASE: Final[str] = """
.dmui-list-empty { display: grid; justify-items: center; gap: $space-xs; padding: $space-xl $space-md; text-align: center; color: $text-secondary; font-family: $font-body; font-size: $font-size-sm; }
.dmui-list-empty__mark { inline-size: 2rem; block-size: 2rem; border: 2px solid $border-strong; border-radius: $radius-full; }
.dmui-list-empty--empty .dmui-list-empty__mark { background: $surface-secondary; }
.dmui-list-empty--no_match .dmui-list-empty__mark { border-style: dashed; }
.dmui-list-empty--failed .dmui-list-empty__mark { border-color: $status-negative-indicator; background: $status-negative-surface; }
.dmui-list-empty__title { margin: 0; color: $text-primary; font-size: $font-size-base; font-weight: $font-weight-semibold; }
.dmui-list-empty--failed .dmui-list-empty__title { color: $status-negative-foreground; }
.dmui-list-empty__message { margin: 0; max-inline-size: 36rem; }
.dmui-list-empty__actions { display: flex; flex-wrap: wrap; justify-content: center; gap: $space-xs; padding-block-start: $space-2xs; }
.dmui-table__empty-row > td { padding: 0; }
@media (pointer: coarse) {
  .dmui-list-empty .dmui-button { min-block-size: 2.75rem; }
}
@media (max-width: 39.999rem) {
  .dmui-list-empty { padding-inline: $space-sm; }
}
"""

_TOKEN = re.compile(r"\$([a-z][a-z0-9-]*)")


def empty_css(token_prefix: str) -> str:
    """The rules above with each ``$name`` resolved to ``var(<prefix>name)``."""
    return _TOKEN.sub(lambda m: f"var({token_prefix}{m.group(1)})", _BASE).strip("\n")
