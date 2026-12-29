# ruff: noqa: E501
"""Action parts: reading action declarations by shape, and the component contract.

Drawing only. A module declares an action once (U1 will supply the types); the
templates in ``dotmac_ui/components/actions.html`` draw the button, the row menu
item and the bulk item from the same declaration. This module reads a
declaration by SHAPE, a mapping or any object with the fields below, so it needs
no import from the module that declares it.

Fields read: ``code``, ``label``, ``tone``, ``allowed`` (the permission result),
``applies`` (legal for this record's state; absent means legal), ``reason``,
``confirm`` (the effect in words, or none), ``url``, ``confirm_url``, ``bulk``
and ``fields``. Hidden is not enough: the command checks permission, state and
version again when it runs.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from dotmac_ui.components import ACTION_PARTS

#: The words the parts need, by id. The host declares them; nothing is typed here.
__all__ = [
    "ACTION_PARTS",
    "ACTION_WORD_IDS",
    "ActionView",
    "TONES",
    "check_words",
    "drawable_actions",
    "read_action",
]

ACTION_WORD_IDS: Final[tuple[str, ...]] = (
    "cancel",
    "confirm",
    "more",
    "selected",
    "title",
    "target",
)

TONES: Final[tuple[str, ...]] = ("neutral", "positive", "info", "warning", "negative")
_CODE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_FIELD_KINDS: Final[tuple[str, ...]] = ("text", "textarea", "select")


@dataclass(frozen=True, slots=True)
class ActionView:
    code: str
    label: str
    tone: str
    allowed: bool
    applies: bool
    reason: str | None
    confirm: str | None
    url: str
    confirm_url: str | None
    bulk: bool
    fields: tuple[Mapping[str, Any], ...]


def _get(raw: Any, name: str, default: Any = None) -> Any:
    if isinstance(raw, Mapping):
        return raw.get(name, default)
    return getattr(raw, name, default)


def read_action(raw: Any) -> ActionView:
    """Read one declaration by shape. Refuses a malformed one rather than drawing it."""
    code = _get(raw, "code")
    if not isinstance(code, str) or not _CODE.match(code):
        raise ValueError(
            "an action needs a code of lowercase letters, digits and . _ -"
        )
    label = _get(raw, "label")
    if not isinstance(label, str) or not label.strip():
        raise ValueError(f"action {code!r} needs a label")
    tone = _get(raw, "tone", "neutral")
    if tone not in TONES:
        raise ValueError(f"action {code!r} has an unknown tone {tone!r}")
    url = _get(raw, "url")
    if not isinstance(url, str) or not url.startswith("/"):
        raise ValueError(f"action {code!r} needs a local url")
    confirm = _get(raw, "confirm") or None
    confirm_url = _get(raw, "confirm_url") or None
    if confirm and not (isinstance(confirm_url, str) and confirm_url.startswith("/")):
        raise ValueError(
            f"action {code!r} confirms, so it needs a confirm_url for use without script"
        )
    fields = tuple(_get(raw, "fields") or ())
    for field in fields:
        if _get(field, "kind", "text") not in _FIELD_KINDS:
            raise ValueError(f"action {code!r} has a field of an unknown kind")
    return ActionView(
        code=code,
        label=label,
        tone=tone,
        allowed=_get(raw, "allowed") is True,  # a missing permission result is a no
        applies=_get(raw, "applies", True) is not False,
        reason=_get(raw, "reason") or None,
        confirm=confirm,
        url=url,
        confirm_url=confirm_url,
        bulk=bool(_get(raw, "bulk", False)),
        fields=fields,
    )


def drawable_actions(
    raw_actions: Iterable[Any], *, bulk: bool = False
) -> tuple[ActionView, ...]:
    """The actions to draw: permitted ones only, and for a bulk bar only those
    declared bulk. A confirming action is always confirmed in bulk."""
    views = (read_action(raw) for raw in raw_actions)
    return tuple(v for v in views if v.allowed and (v.bulk or not bulk))


def check_words(words: Mapping[str, str]) -> Mapping[str, str]:
    """Every word id the parts need must be declared and non-empty."""
    missing = [w for w in ACTION_WORD_IDS if not str(words.get(w, "")).strip()]
    if missing:
        raise ValueError("undeclared action words: " + ", ".join(missing))
    if "{count}" not in words["selected"]:
        raise ValueError("the 'selected' word must hold {count}")
    if "{action}" not in words["title"] or "{target}" not in words["title"]:
        raise ValueError("the 'title' word must hold {action} and {target}")
    if "{count}" not in words["target"] or "{noun}" not in words["target"]:
        raise ValueError("the 'target' word must hold {count} and {noun}")
    return words


#: What U2's owner adds to register these parts. Nothing here edits those files.
REGISTRATION: Final[str] = """\
DONE (U2 owner): ACTION_PARTS now lives in components.py and is in COMPONENTS and __all__;
                __init__.py exports it; build.py adds actions_css after lists_css;
                the manifest lists static/dotmac-ui/js/actions.js.
Left for the host: load actions.js on pages that draw the parts.
Original list:

components.py : import ACTION_PARTS from dotmac_ui.action_parts (or move it in), add
                ACTION_PARTS to COMPONENTS and "ACTION_PARTS" to __all__
__init__.py   : import ACTION_PARTS and list it in __all__
build.py      : from dotmac_ui._actions_css import actions_css
                in render_stylesheet, after screens_css(TOKEN_PREFIX): actions_css(TOKEN_PREFIX),
manifest      : the build lists static/dotmac-ui/js/actions.js with its sha256 and bytes
host          : <script src=".../dotmac-ui/js/actions.js" defer> on pages that draw the parts
"""
