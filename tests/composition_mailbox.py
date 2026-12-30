"""A small application with People and the integrator, started with the REAL
Mailcow connector installed, as on the hosted runner (D-2614).

    python tests/composition_mailbox.py [--no-links] [--off] [--no-gate]

``--no-links``: the application has no pages for links without an account, so the
mailbox link isn't there (the ERP). ``--off``: People is switched off.
``--no-gate``: the gate is taken out, to see the start refused. It composes, or
says why not. No database is opened.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path
from typing import Any


def modules(*, links: bool) -> list[Any]:
    from dotmac_durable_timers.manifest import module as timers
    from dotmac_integration.manifest import module as integration
    from dotmac_kernel.access_link_web import access_link_module
    from dotmac_kernel.calendar_web import calendar_module
    from dotmac_kernel.places_web import places_modules
    from dotmac_numbering.manifest import module as numbering
    from dotmac_party.manifest import module as party
    from dotmac_people.manifest import module as people

    found: list[Any] = [integration, timers, party, people, numbering]
    for made in (calendar_module(), places_modules()):
        found += made if isinstance(made, list | tuple) else [made]
    return [*found, *([access_link_module()] if links else [])]


def compose(listed: list[Any], *, off: bool) -> None:
    from dotmac_kernel import create_app
    from dotmac_kernel.api_documentation import environment_api_documentation_policy
    from dotmac_kernel.assembly import ProductAssemblySpec
    from dotmac_kernel.planes import (
        ModulePlane,
        ModulePlaneSelection,
        supported_plane_sets,
    )
    from dotmac_kernel.prerequisites import PrerequisiteBinding
    from dotmac_kernel.surface_selection import SELECT_ALL

    planes = []
    for manifest in listed:
        sets = supported_plane_sets(manifest)
        if len(sets) > 1:
            tenant = [one for one in sets if ModulePlane.TENANT in one] or sets
            planes.append(ModulePlaneSelection(manifest.code, min(tenant, key=len)))
    create_app(
        ProductAssemblySpec(
            name="small-staff",
            modules=listed,
            module_planes=tuple(planes),
            prerequisite_bindings=tuple(
                PrerequisiteBinding(name, "small_0001", "application")
                for name in sorted(
                    {n for m in listed for n in getattr(m, "runtime_requires", ())}
                )
            ),
            surface_selection=SELECT_ALL,
            api_documentation=environment_api_documentation_policy(),
            web_enabled=False,
            disabled_modules=frozenset({"people"} if off else ()),
        )
    )


def without_gate() -> None:
    from dotmac_integration import equipment
    from dotmac_people import mailbox_link

    kept = tuple(
        given
        for given in mailbox_link.module.contributions
        if given.point != equipment.GATE_POINT
    )
    assert len(kept) < len(mailbox_link.module.contributions), "no gate to take out"
    mailbox_link.module = replace(mailbox_link.module, contributions=kept)
    equipment._ANSWERED.clear()


def main(asked: list[str]) -> int:
    from dotmac_connector_mailcow import PLUGIN
    from dotmac_integration.capability_registry import capability_registry
    from dotmac_integration.connector_source import install_connector_source
    from dotmac_integration.discovery import ConnectorRegistry

    install_connector_source(lambda: ConnectorRegistry((PLUGIN,)))
    if "--no-gate" in asked:
        without_gate()
    try:
        compose(modules(links="--no-links" not in asked), off="--off" in asked)
    except Exception as refused:  # the answer this file exists to give
        print(f"does not start: {type(refused).__name__}: {refused}")
        return 1
    mail = "mail.account.v1" in capability_registry().declared_ids
    print("starts; a mailbox can be asked for:", "yes" if mail else "no")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.exit(main(sys.argv[1:]))
