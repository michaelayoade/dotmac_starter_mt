"""Plain value shapes a screen shows: a state-carrying value and a status.

Pure data. No framework, no database, no template engine. ``StateValue`` keeps
"why is there no value" apart (unknown, stale, unavailable, not applicable) so
an unknown never renders as zero. ``StatusView`` is a label and a tone the host
has already resolved from its stored status.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

__all__ = ["StateKind", "StateValue", "StatusView", "STATUS_TONES"]

#: The tones the status badge draws. Any other tone is refused at construction.
STATUS_TONES: tuple[str, ...] = ("neutral", "positive", "info", "warning", "negative")


class StateKind(StrEnum):
    present = "present"
    unknown = "unknown"  # not loaded / failed to resolve
    stale = "stale"  # a value exists but may be outdated
    unavailable = "unavailable"  # the owning source is down
    not_applicable = "not_applicable"  # the field does not apply to this record


@dataclass(frozen=True, slots=True)
class StateValue:
    """A value that carries its own state and freshness.

    ``value`` is only meaningful when ``kind`` is ``present`` or ``stale``.
    A template checks ``is_present`` and otherwise draws ``placeholder``.
    """

    kind: StateKind
    value: Any = None
    as_of: datetime | None = None

    def __post_init__(self) -> None:
        renderable = self.kind in (StateKind.present, StateKind.stale)
        if renderable and self.value is None:
            raise ValueError("Present and stale state requires a value")
        if not renderable and (self.value is not None or self.as_of is not None):
            raise ValueError("Absent state cannot carry a value or freshness")
        if self.as_of is not None and self.as_of.tzinfo is None:
            raise ValueError("State freshness must be timezone-aware")

    @classmethod
    def present(cls, value: Any, *, as_of: datetime | None = None) -> StateValue:
        return cls(StateKind.present, value, as_of)

    @classmethod
    def stale(cls, value: Any, *, as_of: datetime | None = None) -> StateValue:
        return cls(StateKind.stale, value, as_of)

    @classmethod
    def unknown(cls) -> StateValue:
        return cls(StateKind.unknown)

    @classmethod
    def unavailable(cls) -> StateValue:
        return cls(StateKind.unavailable)

    @classmethod
    def not_applicable(cls) -> StateValue:
        return cls(StateKind.not_applicable)

    @property
    def is_present(self) -> bool:
        return self.kind in (StateKind.present, StateKind.stale)

    @property
    def is_stale(self) -> bool:
        return self.kind is StateKind.stale

    @property
    def placeholder(self) -> str:
        """Text drawn when the value is not renderable as itself."""
        return {
            StateKind.present: "",
            StateKind.stale: "",
            StateKind.unknown: "Unknown",
            StateKind.unavailable: "Unavailable",
            StateKind.not_applicable: "\u2014",
        }[self.kind]


@dataclass(frozen=True, slots=True)
class StatusView:
    """A resolved status: the words and the tone. The host maps its own value."""

    label: str
    tone: str = "neutral"

    def __post_init__(self) -> None:
        if not isinstance(self.label, str) or not self.label.strip():
            raise ValueError("A status needs a label")
        if self.tone not in STATUS_TONES:
            raise ValueError(f"Unknown status tone {self.tone!r}")
