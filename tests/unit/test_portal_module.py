"""The portal brings the pages of the sign-ins an app lists and names no module."""

from __future__ import annotations

from pathlib import Path

import dotmac_portal
import pytest
from dotmac_kernel.modules import ModuleManifest, ModuleRegistry
from dotmac_kernel.portal_web import portal_signin_module
from dotmac_kernel.web_surfaces import CUSTOMER, INSTALLER, RESELLER, STAFF
from dotmac_portal import module


def _audiences(*listed: ModuleManifest) -> set[str]:
    return {
        surface.audience
        for made in ModuleRegistry._with_links([module, *listed])
        if made.code.startswith("portal") and "signin" not in made.code
        for surface in made.web_surfaces
    }


def test_without_a_sign_in_there_are_no_outside_pages() -> None:
    # the staff's own records, and nothing else
    assert _audiences() == {STAFF}


@pytest.mark.parametrize("who", [CUSTOMER, RESELLER, INSTALLER])
def test_a_sign_in_brings_that_portals_pages_and_no_other(who: str) -> None:
    listed = portal_signin_module(who, facet=f"{who}_portal")
    assert _audiences(listed) == {STAFF, who}


def test_the_portal_imports_the_kernel_and_no_module() -> None:
    root = Path(dotmac_portal.__file__).parent
    imported = {
        line.split()[1].split(".")[0]
        for path in root.glob("*.py")
        for line in path.read_text().splitlines()
        if line.startswith(("from dotmac_", "import dotmac_"))
    }
    assert imported <= {"dotmac_kernel", "dotmac_portal"}
