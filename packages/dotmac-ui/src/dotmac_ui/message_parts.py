# ruff: noqa: E501
"""Messages after an action: one host in the shell.

Drawing and validation only. A message is ``(tone, text)``. The host draws the
messages of the page it is on; success, info and warnings leave by themselves
after a time the host declares (``leave_ms``, from a setting), errors stay until
dismissed. The part works after a redirect and without script:

* after a redirect, the server keeps the messages (in its session) with
  ``pack_messages`` and hands them back through ``unpack_messages`` on the next
  page, which refuses anything malformed rather than drawing it;
* without script the messages are plain markup on the page, and a dismiss
  button is a no-op that the next page load clears.

Every word is an argument (``MESSAGE_WORD_IDS``).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final

from dotmac_ui.components import MESSAGE_HOST

__all__ = [
    "MESSAGE_HOST",
    "MESSAGE_WORD_IDS",
    "TONES",
    "Message",
    "check_words",
    "drawable_messages",
    "pack_messages",
    "read_message",
    "unpack_messages",
]

#: Words by id: the host region's label and the dismiss button's label.
MESSAGE_WORD_IDS: Final[tuple[str, ...]] = ("messages", "dismiss")

#: Tones a message may have. ``negative`` is an error: it never leaves by itself.
TONES: Final[tuple[str, ...]] = ("positive", "info", "warning", "negative")
STAYING_TONES: Final[frozenset[str]] = frozenset({"negative"})

MAX_MESSAGES: Final[int] = 5
MAX_TEXT: Final[int] = 300
MAX_PACKED: Final[int] = 4096


@dataclass(frozen=True, slots=True)
class Message:
    tone: str
    text: str

    @property
    def leaves(self) -> bool:
        return self.tone not in STAYING_TONES


def _get(raw: Any, name: str) -> Any:
    return raw.get(name) if isinstance(raw, Mapping) else getattr(raw, name, None)


def read_message(raw: Any) -> Message:
    """Read one message by shape. Refuses a malformed one rather than drawing it."""
    tone, text = _get(raw, "tone"), _get(raw, "text")
    if tone not in TONES:
        raise ValueError(f"unknown message tone {tone!r}")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("a message needs text")
    if len(text) > MAX_TEXT:
        raise ValueError("message text is too long")
    return Message(tone=tone, text=text.strip())


def drawable_messages(raw_messages: Iterable[Any]) -> tuple[Message, ...]:
    """The messages to draw: valid, without repeats, errors first, at most ``MAX_MESSAGES``."""
    seen: set[tuple[str, str]] = set()
    out: list[Message] = []
    for raw in raw_messages:
        message = read_message(raw)
        key = (message.tone, message.text)
        if key not in seen:
            seen.add(key)
            out.append(message)
    out.sort(key=lambda m: m.leaves)  # stable: errors first, order kept within a group
    return tuple(out[:MAX_MESSAGES])


def pack_messages(raw_messages: Iterable[Any]) -> str:
    """Text for the server to keep across a redirect. Empty when there is nothing."""
    messages = drawable_messages(raw_messages)
    if not messages:
        return ""
    packed = json.dumps(
        [[m.tone, m.text] for m in messages], separators=(",", ":"), ensure_ascii=False
    )
    if len(packed) > MAX_PACKED:
        raise ValueError("packed messages are too large")
    return packed


def unpack_messages(packed: str | None) -> tuple[Message, ...]:
    """The messages kept by ``pack_messages``. Anything malformed gives none: a
    damaged or forged value is dropped, never drawn."""
    if not packed or len(packed) > MAX_PACKED:
        return ()
    try:
        data = json.loads(packed)
        if not isinstance(data, list):
            return ()
        return drawable_messages({"tone": t, "text": x} for t, x in data)
    except (ValueError, TypeError):
        return ()


def check_words(words: Mapping[str, str]) -> Mapping[str, str]:
    """Every word id must be declared and non-empty."""
    missing = [w for w in MESSAGE_WORD_IDS if not str(words.get(w, "")).strip()]
    if missing:
        raise ValueError("undeclared message words: " + ", ".join(missing))
    return words


REGISTRATION: Final[str] = """\
DONE (U2 owner): contract moved into components.py (COMPONENTS and __all__), exported by __init__.py,
                its stylesheet joined in build.py, its script listed in the manifest.
                Left for the host: load the script on the pages that draw the part.
"""
