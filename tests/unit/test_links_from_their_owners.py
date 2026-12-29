"""Links that were modules of their own: each loads with both sides listed and
not without one."""

from __future__ import annotations

import pytest
from dotmac_kernel.modules import LinkRef, ModuleManifest, ModuleRegistry

OWNERS = {
    "inventory_procurement": (
        "dotmac_inventory.purchase_link",
        ("inventory", "procurement"),
    ),
    "files_bin": ("dotmac_files.bin", ("files", "records")),
    "learning_bin": ("dotmac_learning.bin", ("files", "learning", "records")),
    "party_identity_check": ("dotmac_party.capabilities", ("party", "integration")),
    "people_assets": ("dotmac_assets.people_care_link", ("people", "assets")),
    "people_duties": (
        "dotmac_compliance_reporting.people_duties_link",
        ("people", "compliance_reporting"),
    ),
    "people_learning": ("dotmac_learning.people_learning_link", ("people", "learning")),
    "people_workforce": ("dotmac_people.workforce_leave", ("people", "workforce")),
}


@pytest.mark.parametrize(("code", "said"), sorted(OWNERS.items()))
def test_a_link_loads_only_with_both_sides(
    code: str, said: tuple[str, tuple[str, ...]]
) -> None:
    path, joins = said
    owner = ModuleManifest(
        code=joins[0],
        version="0.1.0",
        links=(LinkRef(f"{path}:module", joins),),
    )
    others = [ModuleManifest(code=code, version="0.1.0") for code in joins[1:]]
    both = ModuleRegistry._with_links([owner, *others])
    assert code in {module.code for module in both}
    alone = ModuleRegistry._with_links([owner])
    assert code not in {module.code for module in alone}
