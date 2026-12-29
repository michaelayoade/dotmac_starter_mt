"""What the composed modules ask of outside is installed with them (D-2502): no
application lists it, so none can forget it."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from dotmac_durable_timers.manifest import module as timers
from dotmac_durable_timers.run import HEALTH_SINK_PROVIDER_KEY, prepare
from dotmac_integration import equipment, tasks
from dotmac_integration.capability_registry import (
    CapabilityRegistryNotInstalled,
    _reset_capability_registry,
    capability_registry,
)
from dotmac_integration.declared import declared_contracts
from dotmac_integration.manifest import module as integration
from dotmac_kernel import create_app
from dotmac_kernel.api_documentation import api_documentation_policy
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.source_applications import (
    HostApplicationNotInstalledError,
    active_host_application,
    clear_host_application,
)
from dotmac_kernel.surface_selection import SELECT_ALL
from dotmac_party.manifest import module as party

MODULES = (integration, timers, party)


@pytest.fixture(autouse=True)
def _nothing_installed(_installed_capability_registry: None) -> Iterator[None]:
    """Without the unit cases' own vocabulary, as a program starts."""
    _reset_capability_registry()
    yield
    _reset_capability_registry()


def _asked(*modules: object) -> set[str]:
    return {c.capability_id for c in declared_contracts("any", modules)}


def test_installing_the_modules_installs_what_they_ask_for() -> None:
    install_contributions(ContributionRegistry([integration, party]))

    registry = capability_registry()
    assert registry.declared_ids == _asked(integration, party)
    assert registry.declared_ids > _asked(integration) >= {"app.feed.changes.v1"}
    assert {c.owner.application for c in registry.contracts} == {
        active_host_application()
    }


def test_a_switched_off_module_s_stay_and_those_of_one_left_out_do_not() -> None:
    install_contributions(ContributionRegistry([integration, party]), {"party"})
    assert capability_registry().declared_ids == _asked(integration, party)

    install_contributions(ContributionRegistry([integration]))
    assert capability_registry().declared_ids == _asked(integration)


def test_with_integration_off_nothing_is_installed() -> None:
    install_contributions(ContributionRegistry([integration, party]), {"integration"})
    with pytest.raises(CapabilityRegistryNotInstalled, match="installed its modules"):
        capability_registry()


def test_a_program_without_a_name_does_not_start() -> None:
    clear_host_application()
    with pytest.raises(HostApplicationNotInstalledError):
        install_contributions(ContributionRegistry([integration]))
    with pytest.raises(CapabilityRegistryNotInstalled):
        capability_registry()


def _spec() -> ProductAssemblySpec:
    return ProductAssemblySpec(
        name="small-app",
        api_documentation=api_documentation_policy("development"),
        web_enabled=False,
        surface_selection=SELECT_ALL,
        modules=list(MODULES),
        module_planes=(
            ModulePlaneSelection(
                module="durable_timers",
                planes=(ModulePlane.TENANT, ModulePlane.PLATFORM),
            ),
        ),
        providers={
            HEALTH_SINK_PROVIDER_KEY: SimpleNamespace(job_dead_lettered=lambda *_: None)
        },
    )


def test_the_web_program_and_a_task_process_have_them() -> None:
    clear_host_application()  # create_app says who it is, before its modules
    create_app(_spec())
    assert {c.owner.application for c in capability_registry().contracts} == {
        "small_app"
    }
    # the very question of D-2502: what the reading job asks
    assert tasks.capability_registry().get("app.feed.changes.v1")


def test_the_job_runner_has_them() -> None:
    prepare(_spec(), source_application="small_jobs")
    registry = capability_registry()
    assert registry.declared_ids == _asked(*MODULES)
    assert {c.owner.application for c in registry.contracts} == {"small_jobs"}


def test_the_gates_of_equipment_are_asked_after_the_contracts() -> None:
    """Points are installed by name: the check at start must see this process's
    contracts, not those of an earlier list."""
    names = [p.name for p in ContributionRegistry([integration]).points()]
    assert names.index("integration.capability_contracts") < names.index(
        equipment.GATE_POINT
    )
