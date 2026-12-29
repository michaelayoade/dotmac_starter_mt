"""An account a person confirmed by hand, for where no name check is connected.

Kept: a keyed fingerprint of the payee's record, name, bank and number, never the
number. Any of them changing leaves the account unconfirmed, as does a new key."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any
from uuid import UUID

from dotmac_kernel.lists import purpose_key
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_banking.models import AccountConfirmation


def fingerprint(tenant_id: UUID, ready: Any, number: str) -> str:
    said = json.dumps(
        [
            str(tenant_id),
            list(ready.check_subject),
            ready.payee_name,
            ready.bank_code,
            "".join(number.split()).upper(),
        ]
    )
    key = purpose_key("banking.account_confirmation.v1")
    return hmac.new(key, said.encode(), hashlib.sha256).hexdigest()


def standing(db: Session, tenant_id: UUID, ready: Any, number: str) -> UUID | None:
    """The confirmation that stands for this account now, if one does."""
    return db.scalar(
        select(AccountConfirmation.id).where(
            AccountConfirmation.tenant_id == tenant_id,
            AccountConfirmation.number_fingerprint
            == fingerprint(tenant_id, ready, number),
            AccountConfirmation.status == "standing",
        )
    )


def withdrawn(db: Session, tenant_id: UUID, confirmation_id: UUID) -> bool:
    return (
        db.scalar(
            select(AccountConfirmation.status).where(
                AccountConfirmation.tenant_id == tenant_id,
                AccountConfirmation.id == confirmation_id,
            )
        )
        != "standing"
    )
