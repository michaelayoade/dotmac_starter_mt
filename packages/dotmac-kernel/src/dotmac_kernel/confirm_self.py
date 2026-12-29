"""Confirm with your own code: the signed-in person types their authenticator
code for one press of an action declared ``confirm_self``.

The try is counted and saved in its own session, committed before the action's
command runs, so nothing the action or its request does afterwards takes the
count back. The count and the lock are the sign-in's own. Only an authenticator
code passes, never a recovery code, and a code passes once.

The code is an argument of the runner, never one of the action's values: no
preview, history, kept result or redrawn form holds it, and a road that does not
pass it (the API, a rule, an import, a bulk run) is refused.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from dotmac_kernel import second_factor
from dotmac_kernel.lists import ACTION_WORDS, ActionRefused
from dotmac_kernel.session_runtime import resolve_database_runtime

#: The longest thing looked at.
_LONGEST = 16


@dataclass(frozen=True, slots=True)
class Confirmed:
    """This person typed their code for this press."""

    actor_id: str


def _refuse(word: str) -> ActionRefused:
    return ActionRefused(ACTION_WORDS[word])


def confirm_self(tenant_id: UUID, actor_id: str, code: str) -> Confirmed:
    """Check ``code`` as the actor's own, in a save of its own. Refuses with one
    of the runner's words. An empty box is not counted as a try."""
    code = code.strip()[:_LONGEST]
    if not code:
        raise _refuse("own_code_needed")
    party_id = UUID(actor_id)
    with resolve_database_runtime().tenant_session(tenant_id) as db:
        if not second_factor.enrolled(db, tenant_id=tenant_id, party_id=party_id):
            raise _refuse("own_code_not_set_up")
        # Leaving the block commits, whatever the answer: the try is counted.
        result = second_factor.check(
            db, tenant_id=tenant_id, party_id=party_id, code=code, recovery=False
        ).result
    if result == "totp":
        return Confirmed(actor_id)
    if result == "locked":
        raise _refuse("own_code_locked")
    if result == "unopenable":
        raise _refuse("own_code_unopenable")
    raise _refuse("own_code_wrong")


__all__ = ["Confirmed", "confirm_self"]
