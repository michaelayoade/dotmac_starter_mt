"""Domain exceptions raised by the service layer.

Routes let these bubble to app-level handlers (registered in app/main.py) for
consistent HTTP translation. Same hierarchy as dotmac_starter for portability.
"""

from __future__ import annotations

from typing import Final


class DomainError(Exception):
    """Base class for service-layer errors.

    The class says who is spoken to. A :class:`ConflictError` (the state doesn't
    allow it) and a :class:`BadRequestError` (what was given can't be) carry a
    sentence for the person who pressed: see :data:`SAID_TO_PEOPLE`.
    :class:`NotFoundError` and :class:`ForbiddenError` say only that. Any other
    class is a fault for the log, and its text is shown to nobody.

    ``refusal`` is a stable code for which rule refused, so a screen can answer
    with its own declared word."""

    def __init__(self, *args: object, refusal: str = "") -> None:
        super().__init__(*args)
        self.refusal = refusal


class NotFoundError(DomainError):
    """Requested entity does not exist (or is hidden by RLS — same outcome)."""


class BadRequestError(DomainError):
    """What was given can't be. The message is a sentence for the person."""


class ConflictError(DomainError):
    """The state doesn't allow it. The message is a sentence for the person.

    ``code`` is what the error answer carries, for a caller that must tell one
    conflict from another."""

    def __init__(
        self, *args: object, code: str = "conflict", refusal: str = ""
    ) -> None:
        super().__init__(*args, refusal=refusal)
        self.code = code


class UnauthorizedError(DomainError):
    """Caller's credentials are missing or invalid."""


class ForbiddenError(DomainError):
    """Caller is authenticated (or identified) but the action is not allowed
    by policy — e.g. self-registration while `auth.registration_policy` is
    `closed`. Maps to 403 in `dotmac_kernel.errors`."""


#: The refusals whose message is written for the person who pressed. Steps,
#: lists, forms and the API read this one list.
SAID_TO_PEOPLE: Final = (ConflictError, BadRequestError)


class StartRefused(RuntimeError, ValueError):
    """The app must not start, and why.

    The log hides the text of every other exception. Of this one it writes the
    reasons, so a reason names a setting and what is wrong with it, never its
    value."""

    def __init__(self, *reasons: str) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


class ReferencedError(Exception):
    """An unexpected error already in the log under ``reference``. The answer is
    the plain 500 that shows that number, never anything about the error."""

    def __init__(self, reference: str) -> None:
        super().__init__(reference)
        self.reference = reference


__all__ = [
    "BadRequestError",
    "ConflictError",
    "DomainError",
    "ForbiddenError",
    "NotFoundError",
    "ReferencedError",
    "SAID_TO_PEOPLE",
    "StartRefused",
    "UnauthorizedError",
]
