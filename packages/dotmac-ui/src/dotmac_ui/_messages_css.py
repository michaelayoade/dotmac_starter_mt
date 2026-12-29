# ruff: noqa: E501
"""Styles for the message host (`dmui-messages*`, `dmui-message*`), plain rules.

``$name`` stands for ``var(--dmui-name)``. Tokens only; no inline style. Nothing
animates, so reduced motion has nothing to undo. Private to the build; U2's owner
adds ``messages_css(TOKEN_PREFIX)`` (see ``message_parts.REGISTRATION``).
"""

from __future__ import annotations

import re
from typing import Final

_BASE: Final[str] = """
.dmui-messages { position: sticky; inset-block-start: 4rem; z-index: 19; display: grid; gap: $space-2xs; }
.dmui-messages:empty { display: none; }
dialog .dmui-messages { inset-block-start: 0; }
.dmui-message { display: flex; align-items: flex-start; gap: $space-xs; margin: 0; padding: $space-2xs $space-xs; border: 1px solid $border-default; border-radius: $radius-md; font-family: $font-body; font-size: $font-size-sm; }
.dmui-message[hidden] { display: none; }
.dmui-message--positive { border-color: $status-positive-border; background: $status-positive-surface; color: $status-positive-foreground; }
.dmui-message--info { border-color: $status-info-border; background: $status-info-surface; color: $status-info-foreground; }
.dmui-message--warning { border-color: $status-warning-border; background: $status-warning-surface; color: $status-warning-foreground; }
.dmui-message--negative { border-color: $status-negative-border; background: $status-negative-surface; color: $status-negative-foreground; }
.dmui-message__text { flex: 1 1 auto; min-inline-size: 0; overflow-wrap: anywhere; }
.dmui-message__dismiss { flex: none; inline-size: 1.75rem; block-size: 1.75rem; border: 0; border-radius: $radius-md; background: transparent; color: inherit; font-size: $font-size-base; line-height: 1; cursor: pointer; }
.dmui-message__dismiss:hover { background: $surface-secondary; }
@media (pointer: coarse) {
  .dmui-message__dismiss { inline-size: 2.75rem; block-size: 2.75rem; }
}
"""

_TOKEN = re.compile(r"\$([a-z][a-z0-9-]*)")


def messages_css(token_prefix: str) -> str:
    """The rules above with each ``$name`` resolved to ``var(<prefix>name)``."""
    return _TOKEN.sub(lambda m: f"var({token_prefix}{m.group(1)})", _BASE).strip("\n")
