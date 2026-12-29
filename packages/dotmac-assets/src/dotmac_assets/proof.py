"""A value change says what it rests on, where the company asks for it."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy.orm import Session

from dotmac_assets.settings import PROOF_NEEDED


def proof_of(db: Session, tenant_id: UUID, given: Any) -> str | None:
    """``given`` trimmed; refused when empty and the company asks for one."""
    proof = str(given or "").strip()[:200] or None
    if proof is None and resolve(db, PROOF_NEEDED, tenant_id=tenant_id):
        raise BadRequestError("Say the file or reference this rests on.")
    return proof


__all__ = ["proof_of"]
