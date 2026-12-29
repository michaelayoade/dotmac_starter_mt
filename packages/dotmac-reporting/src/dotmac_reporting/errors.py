"""Refusals. A command that cannot keep its contract raises one of these."""

from __future__ import annotations


class ReportingRefused(ValueError):
    """The request breaks a rule of the report; nothing was written."""


class LayoutRefused(ReportingRefused):
    """A file layout refused; ``at`` names the entry it belongs to: a form
    field, ``column:<n>``, ``columns`` or nothing."""

    def __init__(self, why: str, at: str = "") -> None:
        super().__init__(why)
        self.at = at


class ReportingConflict(ReportingRefused):
    """The record changed (version) or a retry key was reused for other work."""


class ReportingNotFound(ReportingRefused):
    """No such record for this tenant."""


class InvalidCondition(ReportingRefused):
    """A condition list that cannot be saved: a code and the position (from 0,
    ``None`` for the whole list)."""

    def __init__(self, code: str, index: int | None) -> None:
        super().__init__(f"{code} at {index}" if index is not None else code)
        self.code = code
        self.index = index


__all__ = [
    "InvalidCondition",
    "LayoutRefused",
    "ReportingConflict",
    "ReportingNotFound",
    "ReportingRefused",
]
