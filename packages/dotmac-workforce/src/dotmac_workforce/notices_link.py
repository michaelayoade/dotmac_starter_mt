"""Workforce's teams as recipients of a notice: there only with template_studio."""

from __future__ import annotations

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import ModuleManifest
from dotmac_template_studio.notices import RECIPIENT_POINT, RecipientSource

from dotmac_workforce import groups

module = ModuleManifest(
    code="workforce_notices",
    version="0.1.0",
    joins=("workforce", "template_studio"),
    effects=("none",),
    contributions=(
        Contribution(
            RECIPIENT_POINT,
            RecipientSource(
                "workforce.team", members=groups.team, choices=groups.team_choices
            ),
        ),
        Contribution(
            RECIPIENT_POINT,
            RecipientSource("workforce.team_lead", members=groups.lead),
        ),
        Contribution(
            RECIPIENT_POINT,
            RecipientSource(
                "workforce.on_duty",
                members=groups.on_duty,
                choices=groups.on_duty_choices,
            ),
        ),
    ),
)

__all__ = ["module"]
