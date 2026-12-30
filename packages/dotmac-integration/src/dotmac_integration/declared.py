"""The connections the application's modules ask for.

Each module gives ``integration.capability_contracts`` what it asks for, as a
``Partner``: either ``(contracts, results)``, plain payloads by capability, or a
function of the application's name that returns ``CapabilityContract``s. Whose
they are is the application's to say: the kernel knows what this process calls
itself.

``install_declared`` is the point's own ``on_install``: every program that
composes Integration (web, jobs, relay, a task process) installs them as it
installs its modules. No application does it, so none can forget (D-2502)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Final, cast

from dotmac_kernel.source_applications import active_host_application

from dotmac_integration.capability_registry import (
    CapabilityContract,
    CapabilityOwner,
    CapabilityRegistry,
    replace_capability_registry,
)

CONTRACTS_POINT: Final = "integration.capability_contracts"


def declared_contracts(
    application: str, manifests: Iterable[Any]
) -> list[CapabilityContract]:
    """What these modules ask for, said to be ``application``'s."""
    return contracts_of(
        application,
        (
            given.entry
            for manifest in manifests
            # an application feature gives nothing
            for given in getattr(manifest, "contributions", ())
            if given.point == CONTRACTS_POINT
        ),
    )


def contracts_of(
    application: str, entries: Iterable[object]
) -> list[CapabilityContract]:
    """The same, of what the modules gave the point."""
    found: list[CapabilityContract] = []
    for entry in entries:
        said = cast(Any, entry).target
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


def install_declared(entries: tuple[object, ...]) -> None:
    """Every contract of the composed modules, a switched-off one's too: what it
    declared is still what its connections were made against. The gates of
    equipment are asked right after, by their own point."""
    replace_capability_registry(
        CapabilityRegistry.from_declarations(
            contracts_of(active_host_application(), entries) if entries else ()
        )
    )


__all__ = [
    "CONTRACTS_POINT",
    "contracts_of",
    "declared_contracts",
    "install_declared",
]
