"""Usage refusals."""

from __future__ import annotations


class UsageError(Exception):
    """Base usage refusal."""


class Conflict(UsageError):
    """The requested usage change is inadmissible."""


__all__ = ["Conflict", "UsageError"]
