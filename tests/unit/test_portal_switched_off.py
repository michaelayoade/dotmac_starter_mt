"""D-2022: the application starts with the portal switched off."""

from __future__ import annotations

from dataclasses import replace

from dotmac_kernel.app_factory import create_app
from dotmac_kernel.module_choice import needed_by

from app.example.assembly import assembly

PORTALS = {"customer_portal", "reseller_portal", "installer_portal"}


def _facets(off: set[str]) -> set[str]:
    app = create_app(replace(assembly, disabled_modules=frozenset(off)))
    return {facet.code for facet in app.state.web_surface_registry.facets}


def test_a_portal_switched_off_closes_its_pages_and_nothing_else() -> None:
    off = {"portal"}
    while (
        more := {
            user
            for need, users in needed_by(assembly.modules, off).items()
            if need in off
            for user in users
        }
        - off
    ):
        off |= more
    on = _facets(set())
    shut = _facets(off)
    assert PORTALS <= on
    assert shut == on - PORTALS  # the sign-in pages with them; staff's stay
