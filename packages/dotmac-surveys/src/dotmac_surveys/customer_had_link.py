"""Surveys name a customer by a text of their own, so no account can be said to
have none: while both run, a job closes no account as never used. Runs exactly
when surveys and customers run."""

from __future__ import annotations

from uuid import UUID

from dotmac_customers.standing import EVER_HAD_POINT
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy.orm import Session


class _CantSay:
    label = "Surveys"

    def ever_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> None:
        return None


module = ModuleManifest(
    code="surveys_customers_had",
    version="0.1.0",
    joins=("surveys", "customers"),
    effects=("none",),
    contributions=(
        Contribution(EVER_HAD_POINT, Partner("surveys.cannot_say", _CantSay())),
    ),
)

__all__ = ["module"]
