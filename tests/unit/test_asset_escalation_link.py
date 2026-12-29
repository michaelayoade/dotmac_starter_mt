"""A faulty asset is followed up exactly when assets and escalations both run."""

from __future__ import annotations

import pytest
from dotmac_assets.escalation_link import follow_assets
from dotmac_assets.escalation_link import module as link
from dotmac_assets.manifest import module as assets
from dotmac_kernel.modules import ModuleManifest, ModuleRegistry
from dotmac_operational_escalations import (
    EscalationPorts,
    OutboxEvents,
    default_escalation_ports,
    escalation_ports,
    install_escalation_ports,
)


def test_the_link_is_named_by_assets_and_joins_both() -> None:
    assert link.joins == ("assets", "operational_escalations")
    assert [named.joins for named in assets.links] == [link.joins]
    assert [f.call for f in link.followers] == [follow_assets]


def test_the_links_ports_never_replace_ones_already_installed() -> None:
    class Events:
        def emit(self, db: object, scope: object, event: object) -> None:
            return None

    given = EscalationPorts(Events())
    install_escalation_ports(given)

    default_escalation_ports(EscalationPorts(OutboxEvents()))

    assert escalation_ports() is given


def test_the_default_is_set_where_there_is_none() -> None:
    from dotmac_operational_escalations import clear_escalation_ports

    clear_escalation_ports()
    default_escalation_ports(EscalationPorts(OutboxEvents()))

    assert isinstance(escalation_ports().events, OutboxEvents)


@pytest.mark.parametrize("off", ["assets", "operational_escalations"])
def test_the_links_follower_is_gone_when_either_module_is_off(off: str) -> None:
    both = [
        ModuleManifest(code=code, version="0.1.0", core=False)
        for code in ("assets", "operational_escalations")
    ]
    registry = ModuleRegistry([*both, link])

    assert link.code in registry.enabled_codes()
    assert link.code not in registry.enabled_codes({off})
