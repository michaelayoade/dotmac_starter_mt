"""An area is down: monitoring raises an alert, the network desk takes it,
declares the outage from the alert, the customer behind the device is told and
sees it, it is solved and they are told again.

The alert is raised as the collector raises it; the job that names who is hit
runs as its runner starts it. No page is driven over HTTP.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_assurance.models import Impact, Incident
from dotmac_network_observability.contracts import OpenAlertEvidence
from dotmac_network_observability.service import open_alert_evidence
from dotmac_services.models import ServiceInstance, ServiceOutage
from dotmac_template_studio.models import NoticeMessage
from dotmac_ticketing.screens.tickets import TICKETS
from sqlalchemy import func, select

from tests.scenarios.books import open_books
from tests.scenarios.equipment import assign, olt_with_ont
from tests.scenarios.journey import Held, carry_out, kind
from tests.scenarios.people import Cast, sees
from tests.scenarios.roles import FRONT, NOC, SERVICE_DESK, SETUP
from tests.scenarios.selling import (
    _account,
    _activate,
    _plan,
    _subscribe,
    _tax_code,
    _terms,
    new_customer,
)
from tests.scenarios.service_of import make_service


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J3")
@pytest.mark.journey("J29")
def test_an_outage_from_alert_to_restored(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    device = f"olt-{held.run[:8]}"
    serial = f"ONT{held.run[:8]}".upper()
    olt_with_ont(cast, held, device, serial)

    # a customer with a running service on the device
    for name, step in (
        ("books", open_books),
        ("terms", _terms),
        ("plan", _plan),
        ("tax", _tax_code),
    ):
        with cast.staff("setup", SETUP) as ctx:
            step(ctx, held, f"{key}:{name}")
    with cast.staff("front", FRONT) as ctx:
        opened = new_customer(
            ctx,
            "Walk",
            f"Caller {held.run[:8]}",
            email=f"caller-{held.run[:8]}@example.com",
        )
        held.ids["customer"] = str(opened.account.id)
    for name, step in (("account", _account), ("subscribe", _subscribe)):
        with cast.staff("front", FRONT) as ctx:
            step(ctx, held, f"{key}:{name}")
    service = make_service(cast, held, key)
    with cast.staff("service desk", SERVICE_DESK) as ctx:
        carry_out(
            ctx,
            ServiceInstance,
            "installed",
            service,
            key=f"{key}:installed",
            values={"device": serial, "why": "Installed by our technician"},
        )
    assign(cast, held, serial, service)
    with cast.staff("front", FRONT) as ctx:
        _activate(ctx, held, f"{key}:activate")
    cast.run_job("services", "run_services")

    # 1. monitoring raises the alert; the desk takes it
    with cast.staff("collector", frozenset()) as ctx:
        alert = open_alert_evidence(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=OpenAlertEvidence(
                device, "port-dark", "critical", held.run, datetime.now(UTC)
            ),
        )
        held.ids["alert"] = str(alert.id)
    model = kind("alert").model
    with cast.staff("noc", NOC) as ctx:
        sees(ctx, "alert", held.ids["alert"])
        carry_out(ctx, model, "take", UUID(held.ids["alert"]), key=f"{key}:take")

    # 2. the outage is declared from the alert; the customer behind it is told
    with cast.staff("noc", NOC) as ctx:
        carry_out(
            ctx,
            model,
            "declare_outage",
            UUID(held.ids["alert"]),
            key=f"{key}:outage",
            values={"what": "No service in the area"},
        )
        held.ids["outage"] = str(
            ctx.db.scalars(
                select(Incident.id).where(Incident.tenant_id == ctx.tenant_id)
            ).one()
        )
    outage = UUID(held.ids["outage"])
    cast.run_job("network_assurance", "name_who_is_hit")
    with cast.staff("noc", NOC) as ctx:
        hit = ctx.db.scalars(
            select(Impact.subject_ref).where(Impact.incident_id == outage)
        ).all()
        assert str(service) in hit, "the service behind the device is not named"
        assert _messages(ctx, outage) == 1, "the customer is not told once"
    cast.run_job("network_assurance", "name_who_is_hit")
    with cast.staff("noc", NOC) as ctx:
        assert _messages(ctx, outage) == 1, "told twice"

    # 3. "there is an outage" where it is asked about: the ticket list's column,
    # the customer's and the service's pages, and the customer's own portal
    customer = UUID(held.ids["customer"])
    with cast.acting("operator", "network_operator") as ctx:
        (keeper,) = active_contributions("ticketing.outages_now")
        said = keeper.target.for_staff(ctx.db, ctx.tenant_id, {customer}, ctx.can)
        assert "No service in the area" in said[customer], said
        row = ctx.db.scalars(
            select(ServiceOutage).where(ServiceOutage.customer_id == customer)
        ).one()
        sees(ctx, "service_outage", row.id)
        assert row.ended_at is None and row.service_id == service
        party = ctx.db.get(CustomerAccount, customer).party_id
    with cast.outside("customer", party) as ctx:
        shown = TICKETS.outside_figures["customer"](
            ctx, select(CustomerAccount.id).where(CustomerAccount.id == customer)
        )
        assert [words for _, words in shown.figures], "the portal says nothing"

    # 4. the alarm closes; the outage stays until a person solves it
    with cast.staff("noc", NOC) as ctx:
        carry_out(ctx, model, "close", UUID(held.ids["alert"]), key=f"{key}:quiet")
        assert ctx.db.get(Incident, outage).resolved_at is None
        carry_out(
            ctx,
            Incident,
            "solve",
            outage,
            key=f"{key}:solve",
            values={"what": "Fibre joined again"},
        )

    # at the end: solved, told again, and no alert left open
    with cast.staff("noc", NOC) as ctx:
        assert ctx.db.get(Incident, outage).resolved_at is not None
        assert _messages(ctx, outage) == 2, "no 'solved' message"
        row = ctx.db.get(model, UUID(held.ids["alert"]), populate_existing=True)
        assert str(getattr(row.state, "value", row.state)) != "open"
    with cast.outside("customer", party) as ctx:
        over = TICKETS.outside_figures["customer"](
            ctx, select(CustomerAccount.id).where(CustomerAccount.id == customer)
        )
        assert not over.figures, "a solved outage still shows"


def _messages(ctx, outage: UUID) -> int:  # type: ignore[no-untyped-def]
    """Messages raised for this outage, both kinds."""
    return int(
        ctx.db.scalar(
            select(func.count())
            .select_from(NoticeMessage)
            .where(
                NoticeMessage.tenant_id == ctx.tenant_id,
                NoticeMessage.dedupe_key.contains(str(outage)),
            )
        )
    )
