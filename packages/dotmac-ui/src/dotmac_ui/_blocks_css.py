# ruff: noqa: E501
"""Styles for the preformatted-text block and the preview frame. Private to the build."""

from __future__ import annotations

import re
from typing import Final

_BASE: Final[str] = """
.dmui-preformatted { margin: 0; max-block-size: 24rem; max-inline-size: 100%; overflow: auto; padding: $space-xs $space-sm; border: 1px solid $border-subtle; border-radius: $radius-md; background: $surface-secondary; color: $text-primary; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: $font-size-sm; white-space: pre-wrap; overflow-wrap: anywhere; }
.dmui-preview-frame { display: block; inline-size: 100%; block-size: 20rem; border: 1px solid $border-default; border-radius: $radius-md; background: $surface-primary; }
"""

_TOKEN = re.compile(r"\$([a-z][a-z0-9-]*)")


def blocks_css(token_prefix: str) -> str:
    """The rules above with each ``$name`` resolved to ``var(<prefix>name)``."""
    return _TOKEN.sub(lambda m: f"var({token_prefix}{m.group(1)})", _BASE).strip("\n")
