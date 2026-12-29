"""Composed beside compliance reporting: who takes over a person's duties is
their manager in the staff directory."""

from __future__ import annotations

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import ModuleManifest
from dotmac_people import manager_to_ask

from dotmac_compliance_reporting.proofs import MANAGER_POINT, ManagerSource

module = ModuleManifest(
    code="people_duties",
    version="0.1.0",
    joins=("people", "compliance_reporting"),
    effects=("none",),
    contributions=(
        Contribution(
            MANAGER_POINT, ManagerSource(code="people", manager=manager_to_ask)
        ),
    ),
)

__all__ = ["module"]
