"""The own code on the roads that are not a list's press: the roles pages and the
JSON API. A road that gives access asks it; one that takes access away never."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.confirm_self import confirm_self
from dotmac_kernel.lists import ActionRefused


def refusal(tenant_id: UUID, actor_id: UUID, code: str) -> str:
    """Nothing when ``code`` is the person's own, else why not. A code passes
    once, and a wrong one is counted."""
    try:
        confirm_self(tenant_id, str(actor_id), code)
    except ActionRefused as exc:
        return exc.word.default if exc.word else exc.reason
    return ""


__all__ = ["refusal"]
