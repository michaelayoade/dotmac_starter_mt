"""One set of loaded modules: what the app, its jobs and its checks ask."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.contributions import (
    Contribution,
    ContributionRegistry,
    ExtensionPoint,
    install_contributions,
    loaded_modules,
)
from dotmac_kernel.modules import (
    MissingModuleDependencyError,
    ModuleManifest,
    ModuleRegistry,
)


@dataclass(frozen=True)
class _Entry:
    code: str


def _modules() -> list[ModuleManifest]:
    owner = ModuleManifest(
        code="owner",
        version="1.0.0",
        extension_points=(ExtensionPoint("owner.things", _Entry),),
    )
    other = ModuleManifest(
        code="other",
        version="1.0.0",
        dependencies=("owner",),
        contributions=(Contribution("owner.things", _Entry("other")),),
    )
    asked = ModuleManifest(
        code="asked",
        version="1.0.0",
        dependencies=("owner",),
        contributions=(Contribution("owner.things", _Entry("asked")),),
        enabled_by_default=False,
    )
    return [owner, other, asked]


def test_switched_off_and_off_by_default_are_both_absent() -> None:
    loaded = ModuleRegistry(_modules()).loaded({"other"})
    assert loaded.codes == {"owner"}
    assert loaded.absent == {"other", "asked"}
    assert loaded.has("owner") and not loaded.has("other")


def test_the_process_set_is_the_registrys() -> None:
    registry = ContributionRegistry(_modules())
    # Only the switched-off names are passed, as the job runner passes them.
    install_contributions(registry, {"other"})
    assert loaded_modules() == ModuleRegistry(_modules()).loaded({"other"})
    from dotmac_kernel.contributions import active_contributions

    assert active_contributions("owner.things") == ()


def test_host_tables_are_always_there_and_module_tables_only_when_loaded() -> None:
    loaded = ModuleRegistry(_modules()).loaded()
    assert loaded.holds(None)
    assert loaded.holds("public")
    assert not loaded.holds("mod_nowhere")


def test_a_set_with_a_missing_dependency_is_refused() -> None:
    with pytest.raises(MissingModuleDependencyError):
        ModuleRegistry(_modules()).loaded({"owner"})


def test_a_switched_off_modules_rights_are_hidden_but_still_reserve_its_roles() -> None:
    from dotmac_kernel.permissions import PermissionCatalogue, PermissionSpec
    from dotmac_staff_workspace.access.roles import (
        code_role_slugs,
        code_roles,
        validate_composition,
    )

    modules = [
        ModuleManifest(code="on", version="1", permissions=(PermissionSpec("on.r"),)),
        ModuleManifest(
            code="off",
            version="1",
            permissions=(PermissionSpec("off.r", default_roles=("offrole",)),),
        ),
    ]
    catalogue = PermissionCatalogue.from_manifests(modules)
    install_contributions(ContributionRegistry(modules), {"off"})
    assert loaded_modules().hidden_rights == {"off.r"}
    assert [role.slug for role in code_roles(catalogue)] == ["admin"]
    assert "offrole" in code_role_slugs(catalogue)
    with pytest.raises(BadRequestError):
        validate_composition(["off.r"], catalogue)
