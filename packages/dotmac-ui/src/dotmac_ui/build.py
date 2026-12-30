"""Generate the published assets from the token vocabulary.

INTERNAL — not part of the consumer contract (`dotmac_ui.INTERNAL_MODULES`). A
consumer references the *output* (`dotmac_ui.assets`); only this repository runs
the generator, via `make ui-build` or `python -m dotmac_ui.build`.

**Why a pure-Python generator and not Tailwind.** ADR-0006 D3 says the package
MAY build its own assets with Tailwind v4; it does not say it must. What U1
publishes is a token layer plus one base rule — there is nothing to compile,
scan, or purge, so introducing npm here would buy a dependency and a
non-hermetic build step in exchange for nothing. The decision that matters to
consumers is the *boundary*, not the tool behind it: when a later slice adds the
component library and does want Tailwind v4 to build it, that changes this file
and changes nothing a consumer does, which is precisely the property D3 is
protecting.

**The output is committed.** The generated stylesheet and manifest are tracked
in git, not gitignored build artifacts, because they ARE the published contract
— a reviewer must see a token change as a diff in the CSS, and an air-gapped
consumer must get working assets from a checkout with no build step.
`test_committed_stylesheet_matches_a_fresh_build` fails if the two drift, so the
committed copy cannot quietly become a fork of its own source.

Generation is deterministic: same tokens in, byte-identical file out.
"""

from __future__ import annotations

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path

from dotmac_ui._actions_css import actions_css
from dotmac_ui._blocks_css import blocks_css
from dotmac_ui._empty_css import empty_css
from dotmac_ui._figures_css import figures_css
from dotmac_ui._form_parts_css import form_parts_css
from dotmac_ui._lists_css import lists_css
from dotmac_ui._map_css import map_css
from dotmac_ui._messages_css import messages_css
from dotmac_ui._refresh_css import refresh_css
from dotmac_ui._screens_css import screens_css
from dotmac_ui._settings_css import settings_css
from dotmac_ui._value_list_css import value_list_css
from dotmac_ui.assets import (
    MANIFEST_RELPATH,
    STYLESHEET_RELPATH,
    TAILWIND_PRESET_RELPATH,
    static_dir,
)
from dotmac_ui.contract import (
    ACCESSIBILITY_TARGET,
    DARK_THEME_SELECTORS,
    TOKEN_PREFIX,
    UI_CONTRACT_VERSION,
)
from dotmac_ui.tokens import (
    REDUCED_MOTION_DURATION,
    TOKENS,
    channel_variable,
    colour_tokens,
    declarations,
    iter_categories,
    resolve_color,
    tokens_in,
)


def _channels(hex_colour: str) -> str:
    """`#3b82f6` -> `59 130 246`, the space-separated form `rgb()` wants.

    Tailwind synthesises `bg-brand-500/50` as `rgb(<channels> / 0.5)`, so it
    needs the components separately. A variable holding a complete colour cannot
    take an alpha modifier at all — the utility silently renders opaque.
    """
    value = hex_colour.lstrip("#")
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    if len(value) != 6:
        raise ValueError(f"expected a 6-digit hex colour, got {hex_colour!r}")
    return " ".join(str(int(value[i : i + 2], 16)) for i in (0, 2, 4))


def _channel_declarations(mode: str) -> list[tuple[str, str]]:
    """`(--dmui-…-rgb, "R G B")` for every colour token, resolved for `mode`."""
    return [
        (
            channel_variable(design_token.name),
            _channels(resolve_color(design_token.name, mode)),
        )
        for design_token in colour_tokens()
    ]


_INDENT = "  "


def _banner(package_version: str) -> str:
    return "\n".join(
        (
            "/*!",
            " * dotmac-ui — the DotMac shared UI design system.",
            f" * UI contract version: {UI_CONTRACT_VERSION}",
            f" * Package version:     {package_version}",
            f" * Accessibility:       {ACCESSIBILITY_TARGET}",
            " *",
            " * GENERATED FILE — do not edit by hand. The source of truth is",
            " * dotmac_ui/tokens.py; rebuild with `make ui-build`.",
            " *",
            " * This file is self-contained: no @import, no remote origin, no",
            " * web font, no CDN. It needs no preprocessor and no particular",
            " * Tailwind major — see dotmac_ui/assets.py.",
            " */",
        )
    )


def _root_block() -> str:
    lines = [":root {"]
    first = True
    for category, members in iter_categories():
        if not first:
            lines.append("")
        first = False
        lines.append(f"{_INDENT}/* {category} */")
        for design_token in members:
            lines.append(f"{_INDENT}{design_token.variable}: {design_token.value};")
    lines.append("")
    lines.append(f"{_INDENT}/* channel forms, for alpha modifiers — see _channels */")
    for variable, value in _channel_declarations("light"):
        lines.append(f"{_INDENT}{variable}: {value};")
    lines.append("}")
    return "\n".join(lines)


def _dark_block() -> str:
    selector = ",\n".join(DARK_THEME_SELECTORS)
    lines = [
        "/* Dark mode. Only the mode-DEPENDENT roles are restated: the ramps are",
        " * identical in both modes, so a runtime brand override re-declares them",
        " * once and every role that points at them follows. `.dark` is honoured",
        " * alongside the package's own attribute so a host already using",
        " * Tailwind's class strategy needs no template change. */",
        f"{selector} {{",
    ]
    for variable, value in declarations("dark"):
        lines.append(f"{_INDENT}{variable}: {value};")
    lines.append("")
    lines.append(f"{_INDENT}/* channel forms restated: an alpha modifier must")
    lines.append(f"{_INDENT} * darken with its colour, not stay on the light one. */")
    for variable, value in _channel_declarations("dark"):
        lines.append(f"{_INDENT}{variable}: {value};")
    lines.append("}")
    return "\n".join(lines)


def _reduced_motion_block() -> str:
    lines = [
        "/* WCAG 2.2 SC 2.3.3 — a user who asks for reduced motion gets it from",
        f" * the token layer, not from each component. {REDUCED_MOTION_DURATION}"
        " rather than 0s so",
        " * transitionend/animationend handlers still fire and no interaction",
        " * that waits on one can hang. */",
        "@media (prefers-reduced-motion: reduce) {",
        f"{_INDENT}:root {{",
    ]
    for design_token in tokens_in("motion"):
        if design_token.name.startswith("duration-"):
            lines.append(
                f"{_INDENT * 2}{design_token.variable}: {REDUCED_MOTION_DURATION};"
            )
    lines.append(f"{_INDENT}}}")
    lines.append("}")
    return "\n".join(lines)


def _base_block() -> str:
    return "\n".join(
        (
            "/* The base rule this contract ships. WCAG 2.2 SC 2.4.11 (focus",
            " * appearance) is a token-layer promise, so the indicator itself is",
            " * defined here rather than left to each consumer to re-derive.",
            " * Deliberately unlayered and at (0,1,0) specificity: an @layer would",
            " * lose to every unlayered rule in the host stylesheet, which would",
            " * silently give the promise away. */",
            ":focus-visible {",
            f"{_INDENT}outline: var({TOKEN_PREFIX}focus-ring-width) solid "
            f"var({TOKEN_PREFIX}focus-ring-color);",
            f"{_INDENT}outline-offset: var({TOKEN_PREFIX}focus-ring-offset);",
            "}",
        )
    )


def _components_block() -> str:
    """Styling for the published Jinja components (`dotmac_ui.components`).

    Every declaration resolves through a token, so a consumer that overrides the
    `--dmui-*` ramps re-themes the components for free and never has to restyle
    this markup. Selectors are single-class (0,1,0) and unlayered for the same
    reason as the focus rule above: an `@layer` would lose to every unlayered
    rule in the host stylesheet.

    A class emitted here that is not in `PUBLISHED_COMPONENT_CLASSES` fails
    `test_no_component_class_is_published_without_its_contract`, so the
    stylesheet cannot grow a component the contract has not declared.
    """
    return "\n".join(
        (
            "/* Published components. Contracts: dotmac_ui.components.COMPONENTS */",
            ".dmui-empty-state {",
            f"{_INDENT}display: flex;",
            f"{_INDENT}flex-direction: column;",
            f"{_INDENT}align-items: center;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-sm);",
            f"{_INDENT}padding: var({TOKEN_PREFIX}space-3xl) "
            f"var({TOKEN_PREFIX}space-lg);",
            f"{_INDENT}text-align: center;",
            "}",
            "",
            ".dmui-empty-state__visual {",
            f"{_INDENT}display: inline-grid;",
            f"{_INDENT}width: var({TOKEN_PREFIX}space-3xl);",
            f"{_INDENT}height: var({TOKEN_PREFIX}space-3xl);",
            f"{_INDENT}place-items: center;",
            f"{_INDENT}border-radius: var({TOKEN_PREFIX}radius-full);",
            f"{_INDENT}background: var({TOKEN_PREFIX}surface-secondary);",
            f"{_INDENT}color: var({TOKEN_PREFIX}text-muted);",
            "}",
            "",
            ".dmui-empty-state__icon {",
            f"{_INDENT}width: var({TOKEN_PREFIX}space-xl);",
            f"{_INDENT}height: var({TOKEN_PREFIX}space-xl);",
            "}",
            "",
            ".dmui-empty-state__title {",
            f"{_INDENT}margin: 0;",
            f"{_INDENT}color: var({TOKEN_PREFIX}text-primary);",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-base);",
            f"{_INDENT}font-weight: var({TOKEN_PREFIX}font-weight-semibold);",
            f"{_INDENT}line-height: var({TOKEN_PREFIX}line-height-normal);",
            "}",
            "",
            ".dmui-empty-state__message {",
            f"{_INDENT}margin: 0;",
            f"{_INDENT}color: var({TOKEN_PREFIX}text-secondary);",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-sm);",
            f"{_INDENT}line-height: var({TOKEN_PREFIX}line-height-normal);",
            "}",
            "",
            ".dmui-empty-state__action {",
            f"{_INDENT}display: inline-flex;",
            f"{_INDENT}align-items: center;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-2xs);",
            f"{_INDENT}padding: var({TOKEN_PREFIX}space-xs) "
            f"var({TOKEN_PREFIX}space-md);",
            f"{_INDENT}border-radius: var({TOKEN_PREFIX}radius-lg);",
            f"{_INDENT}background: var({TOKEN_PREFIX}action-primary-default);",
            f"{_INDENT}color: var({TOKEN_PREFIX}action-primary-on);",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-sm);",
            f"{_INDENT}font-weight: var({TOKEN_PREFIX}font-weight-medium);",
            f"{_INDENT}text-decoration: none;",
            f"{_INDENT}transition: background var({TOKEN_PREFIX}duration-fast) "
            f"var({TOKEN_PREFIX}easing-standard);",
            "}",
            "",
            ".dmui-empty-state__action-icon {",
            f"{_INDENT}width: var({TOKEN_PREFIX}space-md);",
            f"{_INDENT}height: var({TOKEN_PREFIX}space-md);",
            "}",
            "",
            ".dmui-empty-state__action:hover {",
            f"{_INDENT}background: var({TOKEN_PREFIX}action-primary-hover);",
            "}",
            "",
            ".dmui-empty-state__action:active {",
            f"{_INDENT}background: var({TOKEN_PREFIX}action-primary-pressed);",
            "}",
            "",
            ".dmui-map-frame {",
            f"{_INDENT}position: relative;",
            f"{_INDENT}isolation: isolate;",
            f"{_INDENT}inline-size: 100%;",
            f"{_INDENT}min-block-size: var({TOKEN_PREFIX}map-frame-min-block-size);",
            f"{_INDENT}overflow: hidden;",
            f"{_INDENT}border: 1px solid var({TOKEN_PREFIX}border-subtle);",
            f"{_INDENT}border-radius: var({TOKEN_PREFIX}radius-2xl);",
            f"{_INDENT}background: var({TOKEN_PREFIX}surface-secondary);",
            f"{_INDENT}box-shadow: var({TOKEN_PREFIX}shadow-sm);",
            "}",
            "",
            ".dmui-map-frame__canvas {",
            f"{_INDENT}inline-size: 100%;",
            f"{_INDENT}min-block-size: inherit;",
            f"{_INDENT}background: var({TOKEN_PREFIX}surface-secondary);",
            "}",
            "",
            ".dmui-map-frame__state {",
            f"{_INDENT}position: absolute;",
            f"{_INDENT}inset: 0;",
            f"{_INDENT}z-index: 2;",
            f"{_INDENT}display: none;",
            f"{_INDENT}place-items: center;",
            f"{_INDENT}padding: var({TOKEN_PREFIX}space-lg);",
            f"{_INDENT}background: var({TOKEN_PREFIX}surface-overlay);",
            "}",
            "",
            ".dmui-map-frame--ready .dmui-map-frame__state {",
            f"{_INDENT}display: none;",
            "}",
            "",
            ".dmui-map-frame--loading .dmui-map-frame__state,",
            ".dmui-map-frame--empty .dmui-map-frame__state,",
            ".dmui-map-frame--error .dmui-map-frame__state {",
            f"{_INDENT}display: grid;",
            "}",
            "",
            ".dmui-map-frame__state-panel {",
            f"{_INDENT}display: grid;",
            f"{_INDENT}max-inline-size: 32rem;",
            f"{_INDENT}justify-items: center;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-xs);",
            f"{_INDENT}padding: var({TOKEN_PREFIX}space-lg);",
            f"{_INDENT}border: 1px solid;",
            f"{_INDENT}border-radius: var({TOKEN_PREFIX}radius-xl);",
            f"{_INDENT}box-shadow: var({TOKEN_PREFIX}shadow-md);",
            f"{_INDENT}text-align: center;",
            "}",
            "",
            ".dmui-map-frame__state-indicator {",
            f"{_INDENT}display: block;",
            f"{_INDENT}inline-size: var({TOKEN_PREFIX}space-sm);",
            f"{_INDENT}block-size: var({TOKEN_PREFIX}space-sm);",
            f"{_INDENT}border-radius: var({TOKEN_PREFIX}radius-full);",
            f"{_INDENT}background: currentColor;",
            "}",
            "",
            ".dmui-map-frame__state-title {",
            f"{_INDENT}margin: 0;",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-base);",
            f"{_INDENT}font-weight: var({TOKEN_PREFIX}font-weight-semibold);",
            f"{_INDENT}line-height: var({TOKEN_PREFIX}line-height-normal);",
            "}",
            "",
            ".dmui-map-frame__state-message {",
            f"{_INDENT}margin: 0;",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-sm);",
            f"{_INDENT}line-height: var({TOKEN_PREFIX}line-height-normal);",
            "}",
            "",
            ".dmui-map-frame--loading .dmui-map-frame__state-panel {",
            f"{_INDENT}border-color: var({TOKEN_PREFIX}status-info-border);",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-info-surface);",
            f"{_INDENT}color: var({TOKEN_PREFIX}status-info-foreground);",
            "}",
            "",
            ".dmui-map-frame--empty .dmui-map-frame__state-panel {",
            f"{_INDENT}border-color: var({TOKEN_PREFIX}status-neutral-border);",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-neutral-surface);",
            f"{_INDENT}color: var({TOKEN_PREFIX}status-neutral-foreground);",
            "}",
            "",
            ".dmui-map-frame--error .dmui-map-frame__state-panel {",
            f"{_INDENT}border-color: var({TOKEN_PREFIX}status-negative-border);",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-negative-surface);",
            f"{_INDENT}color: var({TOKEN_PREFIX}status-negative-foreground);",
            "}",
            "",
            ".dmui-map-frame__live {",
            f"{_INDENT}position: absolute;",
            f"{_INDENT}inline-size: 1px;",
            f"{_INDENT}block-size: 1px;",
            f"{_INDENT}margin: -1px;",
            f"{_INDENT}overflow: hidden;",
            f"{_INDENT}clip: rect(0 0 0 0);",
            f"{_INDENT}white-space: nowrap;",
            "}",
            "",
            ".dmui-dashboard-grid {",
            f"{_INDENT}display: grid;",
            f"{_INDENT}grid-template-columns: repeat(2, minmax(0, 1fr));",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-lg);",
            f"{_INDENT}inline-size: 100%;",
            "}",
            "",
            ".dmui-dashboard-panel {",
            f"{_INDENT}min-inline-size: 0;",
            f"{_INDENT}overflow: hidden;",
            f"{_INDENT}border: 1px solid var({TOKEN_PREFIX}border-subtle);",
            f"{_INDENT}border-radius: var({TOKEN_PREFIX}radius-xl);",
            f"{_INDENT}background: var({TOKEN_PREFIX}surface-secondary);",
            f"{_INDENT}box-shadow: var({TOKEN_PREFIX}shadow-sm);",
            "}",
            "",
            ".dmui-dashboard-panel--half {",
            f"{_INDENT}grid-column: span 1;",
            "}",
            "",
            ".dmui-dashboard-panel--full {",
            f"{_INDENT}grid-column: 1 / -1;",
            "}",
            "",
            ".dmui-dashboard-panel__header {",
            f"{_INDENT}display: flex;",
            f"{_INDENT}align-items: flex-start;",
            f"{_INDENT}justify-content: space-between;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-md);",
            f"{_INDENT}padding: var({TOKEN_PREFIX}space-lg);",
            "}",
            "",
            ".dmui-dashboard-panel__heading {",
            f"{_INDENT}min-inline-size: 0;",
            "}",
            "",
            ".dmui-dashboard-panel__title {",
            f"{_INDENT}margin: 0;",
            f"{_INDENT}color: var({TOKEN_PREFIX}text-primary);",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-display);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-base);",
            f"{_INDENT}font-weight: var({TOKEN_PREFIX}font-weight-semibold);",
            f"{_INDENT}line-height: var({TOKEN_PREFIX}line-height-snug);",
            "}",
            "",
            ".dmui-dashboard-panel__description {",
            f"{_INDENT}margin: var({TOKEN_PREFIX}space-3xs) 0 0;",
            f"{_INDENT}color: var({TOKEN_PREFIX}text-secondary);",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-xs);",
            f"{_INDENT}line-height: var({TOKEN_PREFIX}line-height-normal);",
            "}",
            "",
            ".dmui-dashboard-panel__action {",
            f"{_INDENT}flex: none;",
            f"{_INDENT}color: var({TOKEN_PREFIX}action-primary-default);",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-sm);",
            f"{_INDENT}font-weight: var({TOKEN_PREFIX}font-weight-medium);",
            f"{_INDENT}text-decoration: none;",
            "}",
            "",
            ".dmui-dashboard-panel__action:hover {",
            f"{_INDENT}text-decoration: underline;",
            "}",
            "",
            ".dmui-dashboard-panel__body {",
            f"{_INDENT}padding: 0 var({TOKEN_PREFIX}space-lg) "
            f"var({TOKEN_PREFIX}space-lg);",
            "}",
            "",
            ".dmui-metric-card {",
            f"{_INDENT}display: flex;",
            f"{_INDENT}min-block-size: 8.875rem;",
            f"{_INDENT}flex-direction: column;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-sm);",
            f"{_INDENT}padding: var({TOKEN_PREFIX}space-lg);",
            f"{_INDENT}border: 1px solid var({TOKEN_PREFIX}border-subtle);",
            f"{_INDENT}border-radius: var({TOKEN_PREFIX}radius-xl);",
            f"{_INDENT}background: var({TOKEN_PREFIX}surface-secondary);",
            f"{_INDENT}color: var({TOKEN_PREFIX}text-primary);",
            f"{_INDENT}box-shadow: var({TOKEN_PREFIX}shadow-sm);",
            f"{_INDENT}text-decoration: none;",
            f"{_INDENT}transition: border-color var({TOKEN_PREFIX}duration-fast) "
            f"var({TOKEN_PREFIX}easing-standard), background "
            f"var({TOKEN_PREFIX}duration-fast) var({TOKEN_PREFIX}easing-standard), "
            f"transform var({TOKEN_PREFIX}duration-fast) "
            f"var({TOKEN_PREFIX}easing-standard);",
            "}",
            "",
            ".dmui-metric-card--link:hover {",
            f"{_INDENT}border-color: var({TOKEN_PREFIX}border-strong);",
            f"{_INDENT}background: var({TOKEN_PREFIX}surface-tertiary);",
            f"{_INDENT}transform: translateY(-1px);",
            "}",
            "",
            ".dmui-metric-card--static {",
            f"{_INDENT}cursor: default;",
            "}",
            "",
            ".dmui-metric-card__heading {",
            f"{_INDENT}display: flex;",
            f"{_INDENT}align-items: center;",
            f"{_INDENT}justify-content: space-between;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-xs);",
            "}",
            "",
            ".dmui-metric-card__label {",
            f"{_INDENT}color: var({TOKEN_PREFIX}text-secondary);",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-xs);",
            f"{_INDENT}line-height: var({TOKEN_PREFIX}line-height-normal);",
            "}",
            "",
            ".dmui-metric-card__value {",
            f"{_INDENT}overflow-wrap: anywhere;",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-mono);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-3xl);",
            f"{_INDENT}font-weight: var({TOKEN_PREFIX}font-weight-medium);",
            f"{_INDENT}line-height: var({TOKEN_PREFIX}line-height-tight);",
            "}",
            "",
            ".dmui-metric-card__details {",
            f"{_INDENT}display: flex;",
            f"{_INDENT}flex-direction: column;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-3xs);",
            f"{_INDENT}margin-block-start: auto;",
            "}",
            "",
            ".dmui-metric-card__primary-detail {",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-mono);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-xs);",
            "}",
            "",
            ".dmui-metric-card__secondary-detail {",
            f"{_INDENT}color: var({TOKEN_PREFIX}text-muted);",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-xs);",
            "}",
            "",
            ".dmui-metric-card--neutral .dmui-metric-card__primary-detail {",
            f"{_INDENT}color: var({TOKEN_PREFIX}status-neutral-foreground);",
            "}",
            ".dmui-metric-card--positive .dmui-metric-card__primary-detail {",
            f"{_INDENT}color: var({TOKEN_PREFIX}status-positive-foreground);",
            "}",
            ".dmui-metric-card--info .dmui-metric-card__primary-detail {",
            f"{_INDENT}color: var({TOKEN_PREFIX}status-info-foreground);",
            "}",
            ".dmui-metric-card--warning .dmui-metric-card__primary-detail {",
            f"{_INDENT}color: var({TOKEN_PREFIX}status-warning-foreground);",
            "}",
            ".dmui-metric-card--negative .dmui-metric-card__primary-detail {",
            f"{_INDENT}color: var({TOKEN_PREFIX}status-negative-foreground);",
            "}",
            "",
            ".dmui-notice-banner {",
            f"{_INDENT}display: flex;",
            f"{_INDENT}align-items: center;",
            f"{_INDENT}justify-content: space-between;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-md);",
            f"{_INDENT}padding: var({TOKEN_PREFIX}space-sm) "
            f"var({TOKEN_PREFIX}space-md);",
            f"{_INDENT}border: 1px solid var({TOKEN_PREFIX}status-warning-border);",
            f"{_INDENT}border-radius: var({TOKEN_PREFIX}radius-lg);",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-warning-surface);",
            f"{_INDENT}color: var({TOKEN_PREFIX}status-warning-foreground);",
            "}",
            "",
            ".dmui-notice-banner__content {",
            f"{_INDENT}display: flex;",
            f"{_INDENT}min-inline-size: 0;",
            f"{_INDENT}align-items: center;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-xs);",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-xs);",
            "}",
            "",
            ".dmui-notice-banner__indicator {",
            f"{_INDENT}inline-size: var({TOKEN_PREFIX}space-xs);",
            f"{_INDENT}block-size: var({TOKEN_PREFIX}space-xs);",
            f"{_INDENT}flex: none;",
            f"{_INDENT}border-radius: var({TOKEN_PREFIX}radius-full);",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-warning-indicator);",
            "}",
            "",
            ".dmui-notice-banner__title {",
            f"{_INDENT}white-space: nowrap;",
            "}",
            "",
            ".dmui-notice-banner__message {",
            f"{_INDENT}overflow: hidden;",
            f"{_INDENT}text-overflow: ellipsis;",
            f"{_INDENT}white-space: nowrap;",
            "}",
            "",
            ".dmui-notice-banner__dismiss {",
            f"{_INDENT}display: inline-grid;",
            f"{_INDENT}inline-size: 2rem;",
            f"{_INDENT}block-size: 2rem;",
            f"{_INDENT}flex: none;",
            f"{_INDENT}place-items: center;",
            f"{_INDENT}border: 0;",
            f"{_INDENT}border-radius: var({TOKEN_PREFIX}radius-full);",
            f"{_INDENT}background: transparent;",
            f"{_INDENT}color: inherit;",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-lg);",
            f"{_INDENT}cursor: pointer;",
            "}",
            "",
            ".dmui-line-chart {",
            f"{_INDENT}display: grid;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-md);",
            "}",
            "",
            ".dmui-line-chart__header {",
            f"{_INDENT}display: flex;",
            f"{_INDENT}align-items: flex-start;",
            f"{_INDENT}justify-content: space-between;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-md);",
            "}",
            "",
            ".dmui-line-chart__heading {",
            f"{_INDENT}min-inline-size: 0;",
            "}",
            "",
            ".dmui-line-chart__title {",
            f"{_INDENT}margin: 0;",
            f"{_INDENT}color: var({TOKEN_PREFIX}text-primary);",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-display);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-base);",
            "}",
            "",
            ".dmui-line-chart__description {",
            f"{_INDENT}margin: var({TOKEN_PREFIX}space-3xs) 0 0;",
            f"{_INDENT}color: var({TOKEN_PREFIX}text-secondary);",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-xs);",
            "}",
            "",
            ".dmui-line-chart__toolbar {",
            f"{_INDENT}display: flex;",
            f"{_INDENT}align-items: flex-end;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-sm);",
            "}",
            "",
            ".dmui-line-chart__filter {",
            f"{_INDENT}display: grid;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-3xs);",
            "}",
            "",
            ".dmui-line-chart__filter-label,",
            ".dmui-line-chart__range {",
            f"{_INDENT}color: var({TOKEN_PREFIX}text-muted);",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-xs);",
            "}",
            "",
            ".dmui-line-chart__select {",
            f"{_INDENT}min-block-size: 2.25rem;",
            f"{_INDENT}max-inline-size: 15rem;",
            f"{_INDENT}padding: 0 var({TOKEN_PREFIX}space-sm);",
            f"{_INDENT}border: 1px solid var({TOKEN_PREFIX}border-default);",
            f"{_INDENT}border-radius: var({TOKEN_PREFIX}radius-md);",
            f"{_INDENT}background: var({TOKEN_PREFIX}surface-primary);",
            f"{_INDENT}color: var({TOKEN_PREFIX}text-primary);",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-xs);",
            "}",
            "",
            ".dmui-line-chart__legend {",
            f"{_INDENT}display: flex;",
            f"{_INDENT}flex-wrap: wrap;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-sm);",
            "}",
            "",
            ".dmui-line-chart__legend-item {",
            f"{_INDENT}display: inline-flex;",
            f"{_INDENT}align-items: center;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-2xs);",
            f"{_INDENT}color: var({TOKEN_PREFIX}text-secondary);",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-xs);",
            "}",
            "",
            ".dmui-line-chart__swatch {",
            f"{_INDENT}inline-size: var({TOKEN_PREFIX}space-lg);",
            f"{_INDENT}block-size: 2px;",
            f"{_INDENT}border-radius: var({TOKEN_PREFIX}radius-full);",
            "}",
            "",
            ".dmui-line-chart__swatch--neutral {",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-neutral-foreground);",
            "}",
            ".dmui-line-chart__swatch--positive {",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-positive-foreground);",
            "}",
            ".dmui-line-chart__swatch--info {",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-info-foreground);",
            "}",
            ".dmui-line-chart__swatch--warning {",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-warning-foreground);",
            "}",
            ".dmui-line-chart__swatch--negative {",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-negative-foreground);",
            "}",
            "",
            ".dmui-line-chart__figure {",
            f"{_INDENT}margin: 0;",
            f"{_INDENT}min-inline-size: 0;",
            "}",
            "",
            ".dmui-line-chart__svg {",
            f"{_INDENT}display: block;",
            f"{_INDENT}inline-size: 100%;",
            f"{_INDENT}block-size: auto;",
            f"{_INDENT}min-block-size: 12rem;",
            "}",
            "",
            ".dmui-line-chart__grid {",
            f"{_INDENT}fill: none;",
            f"{_INDENT}stroke: var({TOKEN_PREFIX}border-subtle);",
            f"{_INDENT}stroke-width: 1;",
            "}",
            "",
            ".dmui-line-chart__series {",
            f"{_INDENT}fill: none;",
            f"{_INDENT}stroke-linecap: round;",
            f"{_INDENT}stroke-linejoin: round;",
            f"{_INDENT}stroke-width: 2;",
            "}",
            "",
            ".dmui-line-chart__series--neutral {",
            f"{_INDENT}stroke: var({TOKEN_PREFIX}status-neutral-foreground);",
            "}",
            ".dmui-line-chart__series--positive {",
            f"{_INDENT}stroke: var({TOKEN_PREFIX}status-positive-foreground);",
            "}",
            ".dmui-line-chart__series--info {",
            f"{_INDENT}stroke: var({TOKEN_PREFIX}status-info-foreground);",
            "}",
            ".dmui-line-chart__series--warning {",
            f"{_INDENT}stroke: var({TOKEN_PREFIX}status-warning-foreground);",
            "}",
            ".dmui-line-chart__series--negative {",
            f"{_INDENT}stroke: var({TOKEN_PREFIX}status-negative-foreground);",
            "}",
            "",
            ".dmui-notification-toast {",
            f"{_INDENT}position: fixed;",
            f"{_INDENT}right: var({TOKEN_PREFIX}space-md);",
            f"{_INDENT}bottom: var({TOKEN_PREFIX}space-md);",
            f"{_INDENT}z-index: 70;",
            f"{_INDENT}display: flex;",
            f"{_INDENT}inline-size: min(24rem, calc(100vw - 2rem));",
            f"{_INDENT}align-items: flex-start;",
            f"{_INDENT}justify-content: space-between;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-md);",
            f"{_INDENT}padding: var({TOKEN_PREFIX}space-md);",
            f"{_INDENT}border: 1px solid var({TOKEN_PREFIX}status-info-border);",
            f"{_INDENT}border-radius: var({TOKEN_PREFIX}radius-xl);",
            f"{_INDENT}background: var({TOKEN_PREFIX}surface-elevated);",
            f"{_INDENT}color: var({TOKEN_PREFIX}text-primary);",
            f"{_INDENT}box-shadow: var({TOKEN_PREFIX}shadow-xl);",
            "}",
            "",
            ".dmui-notification-toast__content {",
            f"{_INDENT}min-inline-size: 0;",
            "}",
            "",
            ".dmui-notification-toast__title {",
            f"{_INDENT}display: block;",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-sm);",
            f"{_INDENT}font-weight: var({TOKEN_PREFIX}font-weight-semibold);",
            "}",
            "",
            ".dmui-notification-toast__message {",
            f"{_INDENT}margin: var({TOKEN_PREFIX}space-3xs) 0 0;",
            f"{_INDENT}color: var({TOKEN_PREFIX}text-secondary);",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-xs);",
            f"{_INDENT}line-height: var({TOKEN_PREFIX}line-height-normal);",
            "}",
            "",
            ".dmui-notification-toast__actions {",
            f"{_INDENT}display: flex;",
            f"{_INDENT}align-items: center;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-xs);",
            "}",
            "",
            ".dmui-notification-toast__action {",
            f"{_INDENT}color: var({TOKEN_PREFIX}action-primary-default);",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-xs);",
            f"{_INDENT}font-weight: var({TOKEN_PREFIX}font-weight-medium);",
            f"{_INDENT}text-decoration: none;",
            "}",
            "",
            ".dmui-notification-toast__dismiss {",
            f"{_INDENT}display: inline-grid;",
            f"{_INDENT}inline-size: 2rem;",
            f"{_INDENT}block-size: 2rem;",
            f"{_INDENT}place-items: center;",
            f"{_INDENT}border: 0;",
            f"{_INDENT}border-radius: var({TOKEN_PREFIX}radius-full);",
            f"{_INDENT}background: transparent;",
            f"{_INDENT}color: var({TOKEN_PREFIX}text-secondary);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-lg);",
            f"{_INDENT}cursor: pointer;",
            "}",
            "",
            ".dmui-status-badge {",
            f"{_INDENT}display: inline-flex;",
            f"{_INDENT}align-items: center;",
            f"{_INDENT}gap: var({TOKEN_PREFIX}space-xs);",
            f"{_INDENT}padding: var({TOKEN_PREFIX}space-3xs) "
            f"var({TOKEN_PREFIX}space-xs);",
            f"{_INDENT}border: 1px solid var({TOKEN_PREFIX}status-neutral-border);",
            f"{_INDENT}border-radius: var({TOKEN_PREFIX}radius-full);",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-neutral-surface);",
            f"{_INDENT}color: var({TOKEN_PREFIX}status-neutral-foreground);",
            f"{_INDENT}font-family: var({TOKEN_PREFIX}font-body);",
            f"{_INDENT}font-size: var({TOKEN_PREFIX}font-size-xs);",
            f"{_INDENT}font-weight: var({TOKEN_PREFIX}font-weight-medium);",
            f"{_INDENT}line-height: var({TOKEN_PREFIX}line-height-snug);",
            f"{_INDENT}white-space: nowrap;",
            "}",
            "",
            ".dmui-status-badge__indicator {",
            f"{_INDENT}inline-size: var({TOKEN_PREFIX}space-xs);",
            f"{_INDENT}block-size: var({TOKEN_PREFIX}space-xs);",
            f"{_INDENT}flex: none;",
            f"{_INDENT}border-radius: var({TOKEN_PREFIX}radius-full);",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-neutral-indicator);",
            "}",
            "",
            ".dmui-status-badge--neutral {",
            f"{_INDENT}border-color: var({TOKEN_PREFIX}status-neutral-border);",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-neutral-surface);",
            f"{_INDENT}color: var({TOKEN_PREFIX}status-neutral-foreground);",
            "}",
            "",
            ".dmui-status-badge__label {",
            f"{_INDENT}min-inline-size: 0;",
            f"{_INDENT}overflow: hidden;",
            f"{_INDENT}text-overflow: ellipsis;",
            "}",
            "",
            ".dmui-status-badge--positive {",
            f"{_INDENT}border-color: var({TOKEN_PREFIX}status-positive-border);",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-positive-surface);",
            f"{_INDENT}color: var({TOKEN_PREFIX}status-positive-foreground);",
            "}",
            ".dmui-status-badge--positive .dmui-status-badge__indicator {",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-positive-indicator);",
            "}",
            "",
            ".dmui-status-badge--info {",
            f"{_INDENT}border-color: var({TOKEN_PREFIX}status-info-border);",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-info-surface);",
            f"{_INDENT}color: var({TOKEN_PREFIX}status-info-foreground);",
            "}",
            ".dmui-status-badge--info .dmui-status-badge__indicator {",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-info-indicator);",
            "}",
            "",
            ".dmui-status-badge--warning {",
            f"{_INDENT}border-color: var({TOKEN_PREFIX}status-warning-border);",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-warning-surface);",
            f"{_INDENT}color: var({TOKEN_PREFIX}status-warning-foreground);",
            "}",
            ".dmui-status-badge--warning .dmui-status-badge__indicator {",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-warning-indicator);",
            "}",
            "",
            ".dmui-status-badge--negative {",
            f"{_INDENT}border-color: var({TOKEN_PREFIX}status-negative-border);",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-negative-surface);",
            f"{_INDENT}color: var({TOKEN_PREFIX}status-negative-foreground);",
            "}",
            ".dmui-status-badge--negative .dmui-status-badge__indicator {",
            f"{_INDENT}background: var({TOKEN_PREFIX}status-negative-indicator);",
            "}",
            "",
            "@media (max-width: 55.999rem) {",
            f"{_INDENT}.dmui-dashboard-grid {{",
            f"{_INDENT * 2}grid-template-columns: minmax(0, 1fr);",
            f"{_INDENT}}}",
            f"{_INDENT}.dmui-dashboard-panel--half,",
            f"{_INDENT}.dmui-dashboard-panel--full {{",
            f"{_INDENT * 2}grid-column: 1;",
            f"{_INDENT}}}",
            f"{_INDENT}.dmui-line-chart__header {{",
            f"{_INDENT * 2}flex-direction: column;",
            f"{_INDENT}}}",
            f"{_INDENT}.dmui-line-chart__toolbar {{",
            f"{_INDENT * 2}inline-size: 100%;",
            f"{_INDENT * 2}align-items: stretch;",
            f"{_INDENT * 2}flex-direction: column;",
            f"{_INDENT}}}",
            f"{_INDENT}.dmui-line-chart__select {{",
            f"{_INDENT * 2}inline-size: 100%;",
            f"{_INDENT * 2}max-inline-size: none;",
            f"{_INDENT}}}",
            "}",
            "",
            "@media (max-width: 39.999rem) {",
            f"{_INDENT}.dmui-dashboard-panel__header {{",
            f"{_INDENT * 2}flex-direction: column;",
            f"{_INDENT}}}",
            f"{_INDENT}.dmui-metric-card {{",
            f"{_INDENT * 2}min-block-size: 0;",
            f"{_INDENT * 2}padding: var({TOKEN_PREFIX}space-md);",
            f"{_INDENT}}}",
            f"{_INDENT}.dmui-notice-banner__content {{",
            f"{_INDENT * 2}align-items: flex-start;",
            f"{_INDENT * 2}flex-wrap: wrap;",
            f"{_INDENT}}}",
            f"{_INDENT}.dmui-notice-banner__message {{",
            f"{_INDENT * 2}flex-basis: 100%;",
            f"{_INDENT * 2}white-space: normal;",
            f"{_INDENT}}}",
            f"{_INDENT}.dmui-notification-toast {{",
            f"{_INDENT * 2}right: var({TOKEN_PREFIX}space-xs);",
            f"{_INDENT * 2}bottom: var({TOKEN_PREFIX}space-xs);",
            f"{_INDENT * 2}inline-size: calc(100vw - 1rem);",
            f"{_INDENT}}}",
            "}",
        )
    )


def render_stylesheet(package_version: str) -> str:
    """The complete compiled stylesheet. Deterministic."""
    sections = (
        _banner(package_version),
        _root_block(),
        _dark_block(),
        _reduced_motion_block(),
        _base_block(),
        _components_block(),
        screens_css(TOKEN_PREFIX),
        lists_css(TOKEN_PREFIX),
        actions_css(TOKEN_PREFIX),
        figures_css(TOKEN_PREFIX),
        settings_css(TOKEN_PREFIX),
        empty_css(TOKEN_PREFIX),
        messages_css(TOKEN_PREFIX),
        refresh_css(TOKEN_PREFIX),
        form_parts_css(TOKEN_PREFIX),
        value_list_css(TOKEN_PREFIX),
        blocks_css(TOKEN_PREFIX),
        map_css(TOKEN_PREFIX),
    )
    return "\n\n".join(sections) + "\n"


#: Token category -> the Tailwind theme key it feeds, and the prefix to strip
#: from each token name. Two categories are renamed on the way through:
#: `text-*` would produce `text-text-primary` and `border-*` would produce
#: `border-border-subtle`, because Tailwind derives utility names from the
#: colour group. `content` and `stroke` keep the generated utilities readable.
_COLOR_GROUPS: tuple[tuple[str, str], ...] = (
    ("color", "color-"),
    ("surface", "surface-"),
    ("text", "text-"),
    ("border", "border-"),
    ("action", "action-"),
    ("status", "status-"),
)
_COLOR_GROUP_NAMES = {"text": "content", "border": "stroke", "color": ""}


def _nest(flat: dict[str, str]) -> dict[str, object]:
    """`{"brand-500": v}` -> `{"brand": {"500": v}}`, one level deep.

    Tailwind reads nested groups as `bg-brand-500`; a flat key with a dash works
    too, but nesting is what makes a palette legible in the generated file.
    """
    out: dict[str, object] = {}
    for key, value in flat.items():
        head, _, tail = key.partition("-")
        if tail:
            bucket = out.setdefault(head, {})
            if isinstance(bucket, dict):
                bucket[tail] = value
            continue
        out[key] = value
    return out


def _colors() -> dict[str, object]:
    colors: dict[str, object] = {}
    for category, prefix in _COLOR_GROUPS:
        flat = {
            design_token.name[len(prefix) :]: (
                f"rgb(var({channel_variable(design_token.name)}) / <alpha-value>)"
            )
            for design_token in tokens_in(category)
        }
        group = _COLOR_GROUP_NAMES.get(category, category)
        if group:
            colors[group] = _nest(flat)
        else:
            colors.update(_nest(flat))
    return colors


def _scale(category: str, prefix: str) -> dict[str, str]:
    return {
        design_token.name[len(prefix) :]: f"var({design_token.variable})"
        for design_token in tokens_in(category)
    }


def _literal_scale(category: str, prefix: str) -> dict[str, str]:
    """Resolved values, for places a CSS variable cannot be used.

    Media queries are the case that matters: `@media (min-width: var(--x))` is
    not valid CSS — custom properties are not substituted in a media condition.
    A preset that emitted `var()` for `screens` would compile without complaint
    and silently break every responsive utility, which is the worst shape a bug
    can take here.

    The cost is that breakpoints are baked at build time and a brand override
    cannot move them. That is the correct trade: breakpoints are a layout
    contract, not a brand decision.
    """
    return {
        design_token.name[len(prefix) :]: design_token.value
        for design_token in tokens_in(category)
    }


def render_tailwind_preset(package_version: str) -> str:
    """A Tailwind preset pointing every utility at a token variable.

    Generated rather than written, for the same reason the stylesheet is: a
    hand-maintained preset is a second copy of the token names, and a second
    copy drifts. `dotmac_erp` and `dotmac_sub` have two copies of
    `base/_tokens.css` that are now 48% divergent.

    Utilities resolve to `var(--dmui-*)`, so a consumer's compiled CSS contains
    variable references, not values — one stylesheet swap re-themes it, and dark
    mode needs no `dark:` variant on any element.

    Colour utilities use the published channel variables, so opacity modifiers
    (`bg-brand-500/50`) compile to ``rgb(var(--dmui-...-rgb) / 0.5)``. Runtime
    brand projection therefore updates both ramp channels and every semantic
    role channel that resolves through them; a whole-colour override alone would
    split solid and translucent uses across two palettes.
    """
    preset = {
        "darkMode": ["selector", DARK_THEME_SELECTORS[-1]],
        "theme": {
            "extend": {
                "colors": _colors(),
                "spacing": _scale("space", "space-"),
                "borderRadius": _scale("radius", "radius-"),
                "boxShadow": _scale("shadow", "shadow-"),
                "screens": _literal_scale("breakpoint", "breakpoint-"),
            }
        },
    }
    body = json.dumps(preset, indent=2, sort_keys=False)
    return (
        f"// Generated by dotmac-ui {package_version}. Do not edit.\n"
        f"// UI contract version {UI_CONTRACT_VERSION}.\n"
        "//\n"
        "// Usage, in a consumer's tailwind.config.js:\n"
        "//   const preset = require('<dotmac_ui>/static/"
        f"{TAILWIND_PRESET_RELPATH}');\n"
        "//   module.exports = { presets: [preset], content: [...] };\n"
        "//\n"
        "// Resolve <dotmac_ui> from the installed package rather than copying\n"
        '// this file: `python -c "import dotmac_ui.assets as a;'
        ' print(a.tailwind_preset_path())"`.\n'
        f"module.exports = {body};\n"
    )


def _script_assets() -> list[tuple[str, bytes]]:
    """The hand-written scripts under `static/dotmac-ui/js` and the vendored
    files under `static/dotmac-ui/vendor`, sorted by path.

    They are not generated; the manifest records their digests so a changed
    script fails `ui-check` until `ui-build` re-records it.
    """
    root = static_dir() / "dotmac-ui"
    paths = [*(root / "js").glob("*.js"), *(root / "vendor").rglob("*")]
    return [
        (f"dotmac-ui/{path.relative_to(root).as_posix()}", path.read_bytes())
        for path in sorted(paths)
        if path.is_file()
    ]


def render_manifest(package_version: str, stylesheet: str) -> str:
    """The published asset manifest. Deterministic; ends with a newline."""
    payload = {
        "name": "dotmac-ui",
        "version": package_version,
        "ui_contract_version": UI_CONTRACT_VERSION,
        "token_prefix": TOKEN_PREFIX,
        "token_count": len(TOKENS),
        "assets": [
            {
                "path": STYLESHEET_RELPATH,
                "bytes": len(stylesheet.encode("utf-8")),
                "sha256": sha256(stylesheet.encode("utf-8")).hexdigest(),
            },
            *(
                {
                    "path": relpath,
                    "bytes": len(content),
                    "sha256": sha256(content).hexdigest(),
                }
                for relpath, content in _script_assets()
            ),
        ],
    }
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def rendered_assets(package_version: str) -> dict[str, str]:
    """`{relative path: contents}` for every published asset."""
    stylesheet = render_stylesheet(package_version)
    return {
        STYLESHEET_RELPATH: stylesheet,
        TAILWIND_PRESET_RELPATH: render_tailwind_preset(package_version),
        MANIFEST_RELPATH: render_manifest(package_version, stylesheet),
    }


def write_assets(package_version: str) -> list[Path]:
    """Write every published asset into the package's static directory."""
    written: list[Path] = []
    for relpath, contents in rendered_assets(package_version).items():
        target = static_dir() / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(contents, encoding="utf-8")
        written.append(target)
    return written


def main(argv: list[str] | None = None) -> int:
    from dotmac_ui import __version__

    parser = argparse.ArgumentParser(description="Build the dotmac-ui assets.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail (exit 1) if the committed assets differ from a fresh build "
        "instead of rewriting them.",
    )
    args = parser.parse_args(argv)

    expected = rendered_assets(__version__)
    if args.check:
        stale = [
            relpath
            for relpath, contents in expected.items()
            if not (static_dir() / relpath).is_file()
            or (static_dir() / relpath).read_text(encoding="utf-8") != contents
        ]
        if stale:
            print(
                "dotmac-ui assets are stale; run `make ui-build`:\n  "
                + "\n  ".join(stale),
                file=sys.stderr,
            )
            return 1
        print(f"dotmac-ui assets up to date ({len(expected)} files).")
        return 0

    for path in write_assets(__version__):
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry
    raise SystemExit(main())
