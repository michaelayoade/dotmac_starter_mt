"""The answer to "bill this period again?" goes to whoever asked the charge.

Billing can't import this module, so it is bound into billing's list. The owner
keeps the answer (``ChargeSource.answered``); billing keeps none.
"""

from __future__ import annotations

from dataclasses import fields
from uuid import UUID

from dotmac_billing import VOID_ANSWERS
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.lists import SaidRefusal
from sqlalchemy.orm import Session

from dotmac_money_flows.charging import (
    CHARGE_SOURCES_POINT,
    ChargeSource,
    owner_off,
)
from dotmac_money_flows.contracts import RatedChargeKeyV1


def _answer(
    db: Session,
    tenant_id: UUID,
    key: tuple[str, str, str, str],
    again: bool,
    actor_id: UUID | None,
    why: str,
) -> bool | None:
    # until charge sources can say they keep answers, none can be held back
    if not any(field.name == "answered" for field in fields(ChargeSource)):
        return None
    charge = RatedChargeKeyV1(*key)
    for entry in active_contributions(CHARGE_SOURCES_POINT):
        if isinstance(entry, ChargeSource) and entry.source_kind == charge.source_kind:
            keep = getattr(entry, "answered", None)
            if keep is None:
                return False
            return bool(keep(db, tenant_id, charge, again, actor_id, why))
    # switched off, its owner can keep neither answer: nothing is voided
    if said := owner_off(charge):
        raise SaidRefusal(said)
    return False


if _answer not in VOID_ANSWERS:  # others may listen on it too
    VOID_ANSWERS.append(_answer)
