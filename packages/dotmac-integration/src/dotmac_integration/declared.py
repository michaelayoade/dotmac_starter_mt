"""The connections the application's modules ask for.

Each module gives ``integration.capability_contracts`` what it asks for, as a
``Partner``: either ``(contracts, results)``, plain payloads by capability, or a
function of the application's name that returns ``CapabilityContract``s. Whose
they are is the application's to say, so it names itself here."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Final, cast

from dotmac_integration.capability_registry import (
    CapabilityContract,
    CapabilityOwner,
)

CONTRACTS_POINT: Final = "integration.capability_contracts"


def declared_contracts(
    application: str, manifests: Iterable[Any]
) -> list[CapabilityContract]:
    """What these modules ask for, said to be ``application``'s."""
    found: list[CapabilityContract] = []
    for manifest in manifests:
        # an application feature gives nothing
        for given in getattr(manifest, "contributions", ()):
            if given.point != CONTRACTS_POINT:
                continue
            said = cast(Any, given.entry).target
            if callable(said):
                found += said(application)
                continue
            contracts, results = said
            found += [
                CapabilityContract(
                    capability_id=capability_id,
                    owner=CapabilityOwner(application=application, module=module),
                    summary=summary,
                    command_schema=command,
                    result_schema=results.get(capability_id),
                    observation_schema=observation,
                )
                for capability_id, (
                    module,
                    summary,
                    command,
                    observation,
                ) in contracts.items()
            ]
    return found


__all__ = ["CONTRACTS_POINT", "declared_contracts"]
