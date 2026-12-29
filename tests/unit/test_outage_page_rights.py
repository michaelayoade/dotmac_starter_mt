"""The outage's page looks up the rights its ticket and visit presses ask, so a
person who holds them is offered them (D-966). Not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import contributions
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_kernel.doctype_resource import loaded_resources
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    active_permissions,
    install_permissions,
)
from dotmac_network_assurance import definitions, ticket_link, visit_link
from dotmac_network_assurance import manifest as assurance
from dotmac_network_assurance.models import Incident
from dotmac_staff_workspace.list_runtime import make_context, permission_codes
from dotmac_ticketing.screens.manifest import module as ticketing
from dotmac_work_orders.manifest import module as work_orders

#: what installing contributions sets in the platform (as test_core_links)
_HELD = ("_active", "_datasets", "_grounds", "_followers", "_links")


@pytest.fixture
def composed():
    """Outages, tickets and visits composed, the platform's state put back after."""
    held = {name: getattr(contributions, name) for name in _HELD}
    modules = [ticketing, work_orders, assurance.module]
    install_contributions(ContributionRegistry(modules))
    install_permissions(PermissionCatalogue.from_manifests(modules))
    yield
    for name, value in held.items():
        setattr(contributions, name, value)


def test_a_super_administrator_is_offered_tickets_and_visits(
    db, tenant_row, composed
) -> None:
    item = next(one for one in loaded_resources() if one.model is Incident)

    def super_administrator(code):
        return code in active_permissions().codes()

    ctx = make_context(
        db,
        tenant_row.id,
        SimpleNamespace(id=uuid4()),
        super_administrator,
        permission_codes(item.kind.declared.spec),
    )

    assert ticket_link._Tickets().choices(ctx) == [("ticket", "Ticket")]
    assert visit_link._Visits().choices(ctx) == [("visit", "Visit")]
    # "Link earlier tickets" and its list, and the visit count
    assert ctx.can("ticketing.read") and ctx.can("ticketing.work")
    assert ctx.can("work_orders.visit.read")


def _offered(db, tenant_row, modules, *held: str) -> list[tuple[str, str]]:
    """What "Make a ticket or visit" offers who holds ``held``."""
    install_contributions(ContributionRegistry(modules))
    item = next(one for one in loaded_resources() if one.model is Incident)
    ctx = make_context(
        db,
        tenant_row.id,
        SimpleNamespace(id=uuid4()),
        lambda code: code in held,
        permission_codes(item.kind.declared.spec),
    )
    return definitions._choices(ctx)


_ASKER = (
    "network_assurance.incident.change",
    "network_assurance.incident.ask_visit",
)


def test_who_may_only_ask_is_offered_the_visit_and_no_ticket(
    db, tenant_row, composed
) -> None:
    modules = [ticketing, work_orders, assurance.module]
    links = [ticket_link.module, visit_link.module]

    assert _offered(db, tenant_row, [*modules, *links], *_ASKER) == [("visit", "Visit")]


def test_without_work_orders_no_visit_is_offered(db, tenant_row, composed) -> None:
    modules = [ticketing, assurance.module, ticket_link.module, visit_link.module]

    assert _offered(db, tenant_row, modules, *_ASKER) == []
