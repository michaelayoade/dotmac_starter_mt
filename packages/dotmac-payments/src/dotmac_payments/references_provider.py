"""Who asks the provider for a reference and about it: ``integration_link``,
where the integrator is there. Nobody: nothing is asked, and nothing waiting is
ended because nobody could be asked."""

from __future__ import annotations

from typing import Any, Final

from dotmac_kernel.contributions import ContributionError, partner
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.module_choice import ModuleSwitchedOff

REFERENCES: Final = "payments.references_provider"
NO_CONNECTION: Final = "No connection is chosen for payment references."


def provider_or_none() -> Any:
    try:
        return partner(REFERENCES)
    except (ModuleSwitchedOff, ContributionError):
        return None


def provider() -> Any:
    found = provider_or_none()
    if found is None:
        raise ConflictError(NO_CONNECTION, code="blocked")
    return found


__all__ = ["NO_CONNECTION", "REFERENCES", "provider", "provider_or_none"]
