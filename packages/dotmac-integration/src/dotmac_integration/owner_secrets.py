"""A secret its owner gives a connector at the moment it is needed (ADR-0076).

The application binds the owner's fetch; a connector asks here. Neither imports
the other, and nothing is kept: the owner answers once per open request.
"""

from __future__ import annotations

from typing import Protocol


class OwnerSecretFetch(Protocol):
    def __call__(
        self, *, credential_id: str, secret_version: int, request_ref: str
    ) -> str:
        """The cleartext, or ``LookupError`` / ``ValueError`` to refuse."""
        ...


_BOUND: dict[str, OwnerSecretFetch] = {}


def bind_owner_secret(capability_id: str, fetch: OwnerSecretFetch) -> None:
    _BOUND[capability_id] = fetch


def owner_secret(capability_id: str) -> OwnerSecretFetch | None:
    return _BOUND.get(capability_id)


__all__ = ["OwnerSecretFetch", "bind_owner_secret", "owner_secret"]
