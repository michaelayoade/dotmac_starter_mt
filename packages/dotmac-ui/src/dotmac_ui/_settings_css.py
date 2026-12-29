# ruff: noqa: E501
"""Styles for the settings parts and the brand mark, written as plain rules.

``$name`` stands for ``var(--dmui-name)``. Colours, spaces, radii and shadows all
resolve through tokens, so dark mode follows. 44px (2.75rem) for touch.
No fixed words, no inline style.

Private to the build. U2's owner adds ``settings_css(TOKEN_PREFIX)`` to
``render_stylesheet`` in ``build.py`` (see ``settings_parts.REGISTRATION``).
"""

from __future__ import annotations

import re
from typing import Final

from dotmac_ui.contract import DARK_THEME_SELECTORS

_DARK_DARKLOGO: Final[str] = ", ".join(
    f"{s} .dmui-brand-mark__logo--dark" for s in DARK_THEME_SELECTORS
)
_DARK_LIGHTLOGO: Final[str] = ", ".join(
    f"{s} .dmui-brand-mark:has(.dmui-brand-mark__logo--dark) .dmui-brand-mark__logo--light"
    for s in DARK_THEME_SELECTORS
)

_BASE: Final[str] = """
.dmui-settings { display: grid; grid-template-columns: 14rem minmax(0, 1fr); gap: $space-md; align-items: start; }
.dmui-settings__side { display: grid; gap: $space-sm; min-inline-size: 0; }
.dmui-settings__search { display: flex; gap: $space-xs; }
.dmui-settings__search .dmui-field__control { flex: 1 1 auto; min-inline-size: 0; }
.dmui-settings__groups { display: grid; gap: $space-3xs; }
.dmui-settings__jump { display: grid; gap: $space-3xs; min-inline-size: 0; }
.dmui-settings__jump-title { display: none; list-style: none; cursor: pointer; padding: $space-xs $space-sm; border: 1px solid $border-default; border-radius: $radius-md; background: $surface-primary; font-weight: $font-weight-medium; }
.dmui-settings__jump-title::-webkit-details-marker { display: none; }
.dmui-settings__group { border-radius: $radius-md; }
.dmui-settings__group-title { display: flex; align-items: center; min-block-size: 2rem; padding: 0 $space-xs; border-radius: $radius-md; color: $text-primary; font-size: $font-size-sm; font-weight: $font-weight-semibold; cursor: pointer; }
.dmui-settings__group-title:hover { background: $surface-secondary; }
.dmui-settings__pages { display: grid; gap: $space-3xs; margin: 0; padding: 0 0 0 $space-sm; list-style: none; }
.dmui-settings__page { display: flex; align-items: center; min-block-size: 2rem; padding: 0 $space-xs; border-inline-start: 2px solid transparent; border-radius: $radius-md; color: $text-secondary; font-size: $font-size-sm; text-decoration: none; }
.dmui-settings__page:hover { background: $surface-secondary; color: $text-primary; }
.dmui-settings__page--active { border-inline-start-color: $action-primary-default; color: $text-primary; font-weight: $font-weight-semibold; }
.dmui-settings__main { display: grid; grid-template-columns: minmax(0, 1fr); gap: $space-sm; min-inline-size: 0; }
.dmui-settings__filters { display: flex; flex-wrap: wrap; gap: $space-2xs; }
.dmui-settings__filter { display: inline-flex; align-items: center; gap: $space-2xs; min-block-size: 1.75rem; padding: 0 $space-xs; border: 1px solid $border-default; border-radius: $radius-full; background: $surface-primary; color: $text-primary; font-size: $font-size-sm; text-decoration: none; }
.dmui-settings__filter:hover { background: $surface-secondary; }
.dmui-settings__filter--active { border-color: transparent; background: $action-primary-default; color: $action-primary-on; }
.dmui-settings__filter-count { font-variant-numeric: tabular-nums; }
.dmui-settings__body { display: grid; grid-template-columns: minmax(0, 1fr); gap: $space-sm; min-inline-size: 0; }
.dmui-settings__body > .dmui-form { grid-template-columns: minmax(0, 1fr); align-items: start; }
.dmui-settings__body > .dmui-form > :not(.dmui-settings__item) { grid-column: 1 / -1; }
.dmui-settings__item--wide { grid-column: 1 / -1; }
.dmui-switch-field { min-block-size: 2rem; align-content: center; }
@media (min-width: 40rem) { .dmui-settings__side { position: sticky; inset-block-start: $space-sm; max-block-size: calc(100dvh - 5rem); overflow-y: auto; align-content: start; } }
@media (min-width: 64rem) { .dmui-settings__body > .dmui-form { grid-template-columns: repeat(2, minmax(0, 1fr)); column-gap: $space-md; } }
.dmui-settings__body > *, .dmui-settings-advanced__body > * { min-inline-size: 0; }

.dmui-settings-advanced { border: 1px solid $border-subtle; border-radius: $radius-lg; background: $surface-primary; }
.dmui-settings-advanced__title { display: flex; align-items: center; min-block-size: 2rem; padding: 0 $space-sm; color: $text-secondary; font-size: $font-size-sm; font-weight: $font-weight-medium; cursor: pointer; }
.dmui-settings-advanced__body { display: grid; gap: $space-sm; padding: $space-sm; border-block-start: 1px solid $border-subtle; }

.dmui-settings__current { margin: 0; font-family: $font-display; font-size: $font-size-base; font-weight: $font-weight-semibold; overflow-wrap: anywhere; }
.dmui-settings__item { display: grid; gap: $space-3xs; align-content: start; min-inline-size: 0; }
.dmui-field-notes { display: flex; flex-wrap: wrap; align-items: center; gap: $space-2xs $space-xs; font-size: $font-size-sm; }
.dmui-field-notes__hint { color: $text-secondary; }
.dmui-field-notes__off { color: $text-muted; }

.dmui-color-field, .dmui-choice-field, .dmui-image-field { display: grid; gap: $space-3xs; }
.dmui-color-field__row { display: flex; align-items: center; gap: $space-xs; }
.dmui-color-field__picker { inline-size: 2.5rem; block-size: 2rem; padding: 0; border: 1px solid $border-strong; border-radius: $radius-md; background: $surface-primary; cursor: pointer; }
.dmui-color-field__picker:focus-visible { border-color: $border-focus; }
.dmui-color-field__text { max-inline-size: 8rem; font-family: ui-monospace, monospace; }
.dmui-color-field__text[hidden], .dmui-choice-field__filter[hidden], .dmui-choice-field select[hidden], .dmui-image-field [hidden] { display: none; }

.dmui-image-field__current { display: inline-flex; align-items: center; justify-content: center; max-inline-size: 16rem; padding: $space-xs; border: 1px solid $border-subtle; border-radius: $radius-md; background: $surface-secondary; }
.dmui-image-field__current--dark { background: $surface-sidebar; border-color: $border-sidebar; }
.dmui-image-field__row { display: flex; flex-wrap: wrap; align-items: center; gap: $space-xs; }
.dmui-image-field__input { position: absolute; inline-size: 1px; block-size: 1px; margin: -1px; padding: 0; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
.dmui-image-field__input:focus-visible + .dmui-button { outline: 2px solid $border-focus; outline-offset: 2px; }
.dmui-image-field__input:checked + .dmui-button { border-color: $status-negative-border; }
.dmui-image-field__input:disabled + .dmui-button { opacity: .5; cursor: not-allowed; }
.dmui-image-field__name { min-inline-size: 0; color: $text-secondary; font-size: $font-size-sm; overflow-wrap: anywhere; }
.dmui-image-field__image { display: block; max-inline-size: 100%; max-block-size: 4rem; object-fit: contain; }

.dmui-brand-mark { display: inline-flex; align-items: center; min-inline-size: 0; }
.dmui-brand-mark { flex-wrap: wrap; gap: $space-xs; max-inline-size: 100%; }
.dmui-brand-mark__logo { display: block; inline-size: auto; block-size: auto; object-fit: contain; }
.dmui-brand-mark--shell .dmui-brand-mark__logo { max-block-size: 2rem; max-inline-size: 10rem; }
.dmui-brand-mark--signin .dmui-brand-mark__logo { max-block-size: 3.5rem; max-inline-size: 15rem; }
.dmui-brand-mark__name[hidden] { display: none; }
.dmui-brand-mark__logo--dark { display: none; }
.dmui-brand-mark__name { min-inline-size: 0; max-inline-size: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: $font-weight-semibold; }
.dmui-login__card .dmui-brand-mark { justify-content: center; }
@@DARK@@

@media (pointer: coarse) {
  .dmui-settings__group-title, .dmui-settings__page, .dmui-settings__filter, .dmui-settings-advanced__title { min-block-size: 2.75rem; }
  .dmui-color-field__picker { block-size: 2.75rem; inline-size: 3rem; }
}
@media (max-width: 47.999rem) {
  .dmui-settings { grid-template-columns: minmax(0, 1fr); }
  .dmui-settings__jump-title { display: block; }
  .dmui-settings__group:not([open]) > .dmui-settings__pages { display: none; }
}
"""

_TOKEN = re.compile(r"\$([a-z][a-z0-9-]*)")
_DARK_RULES = (
    f"{_DARK_DARKLOGO} {{ display: block; }}\n{_DARK_LIGHTLOGO} {{ display: none; }}"
)


def settings_css(token_prefix: str) -> str:
    """The rules above with each ``$name`` resolved to ``var(<prefix>name)``."""
    text = _BASE.replace("@@DARK@@", _DARK_RULES)
    return _TOKEN.sub(lambda m: f"var({token_prefix}{m.group(1)})", text).strip("\n")
