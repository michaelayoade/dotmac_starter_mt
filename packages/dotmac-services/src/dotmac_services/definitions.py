"""The service and its causes, said beside their tables.

A service is made from a subscription and changes by its actions only."""

from __future__ import annotations

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    choice,
    existing,
    flag,
    kept,
    kind,
    link,
    link_outside,
    moment,
    none,
    reference,
    shown_to,
    text,
    whole,
)
from dotmac_kernel.web_surfaces import CUSTOMER

from dotmac_services.contracts import (
    Acceptance,
    CauseKind,
    CauseSource,
    ServiceStatus,
)
from dotmac_services.models import (
    CUSTOMER_CATALOG,
    ServiceCause,
    ServiceInstance,
    ServiceOutage,
)

READ = "services.service.read"
WRITE = "services.service.write"
CONTROL = "services.service.control"
OVERRIDE = "services.service.override"
ACCEPT = "services.service.accept"

_SHOWN = Use.LIST | Use.PAGE | Use.FILE
_FOUND = _SHOWN | Use.SEARCH | Use.SORT
_PICKED = _SHOWN | Use.FILTER
_STEPS = none("its status follows from its causes; the actions raise and lift them")

#: The customer sees their own service; they change nothing here.
_OWN_FIELDS = (
    "label",
    "status",
    "visit_said",
    "connection_said",
    "shown_why",
    "activated_at",
    "off_since",
    "fixed_address",
    "delegated_range",
    "speed_said",
    "renewal_said",
)

existing(
    ServiceInstance,
    kind(
        "service",
        "Service",
        read=READ,
        change=WRITE,
        lifecycle=_STEPS,
        sees=EVERYONE_WITH_THE_RIGHT,
        title="label",
        shown=(
            shown_to(
                CUSTOMER,
                fields=_OWN_FIELDS,
                account="customer_id",
                needs="services",
                area="service",
                on_start=True,
            ),
        ),
        ends=kept("What a customer had, and when."),
        never_from_file=(
            "A service is made for a subscription and starts work and charging."
        ),
        # also the record of a service loaded as running (running.create_running)
        made_by=("services.run_services",),
    ),
    # for the create form; nothing is changeable by it
    forms=True,
    label=text("Service", 160, uses=_FOUND),
    customer_id=link_outside(
        "customers",
        "customer",
        "Customer",
        prerequisite=CUSTOMER_CATALOG,
        uses=_PICKED,
    ),
    status=choice("Status", ServiceStatus, uses=_PICKED),
    # its link on the page leads to the plan, where it is paused and resumed
    subscription_id=reference(
        "Plan",
        why="a subscription, where subscriptions are installed",
        of="subscriptions.subscription",
        uses=_SHOWN,
    ),
    why_off=text("Why it is off", 255, uses=_SHOWN),
    shown_why=text("Why it is off", 255, uses=Use.PAGE, former=()),
    off_since=moment("Off since", uses=_SHOWN | Use.SORT),
    activated_at=moment("Started", uses=_PICKED | Use.SORT),
    terminated_at=moment("Ended", uses=_PICKED),
    acceptance=choice("Customer care", Acceptance, uses=_PICKED),
    acceptance_at=moment("Care said at", uses=_SHOWN | Use.SORT),
    acceptance_by=text("Care said by", 160, uses=_SHOWN),
    acceptance_words=text("Care's note", 500, uses=_SHOWN),
    address_id=link_outside(
        "customers",
        "address",
        "Installed at",
        prerequisite=CUSTOMER_CATALOG,
        uses=_SHOWN,
    ),
    served_from_ref=text("Served from", 160, uses=_PICKED),
    device_ref=text("Device", 160, uses=_SHOWN),
    vlan=whole("VLAN", uses=_SHOWN),
    fixed_address=text("Fixed address", 45, uses=_FOUND),
    delegated_range=text("IPv6 range", 64, uses=_FOUND),
    installed_at=moment("Installed", uses=_SHOWN),
    speed_said=text("Speed", 80, uses=_SHOWN),
    last_installed_at=moment("Last installed", uses=_SHOWN),
    override_until=moment("Kept on until", uses=_SHOWN),
    override_reason=text("Kept on because", 255, uses=_SHOWN),
    network_problem=text("Line not yet as ordered", 255, uses=_SHOWN),
    put_back_due=flag("To put back by hand", False, uses=_SHOWN | Use.FILTER),
    put_back_done_at=moment("Put back by hand", uses=_SHOWN),
    stop_due=flag("To stop by hand", False, uses=_SHOWN | Use.FILTER),
    stop_old=flag("To stop, ended long ago", False, uses=_SHOWN | Use.FILTER),
    stop_why=text("To stop why", 120, uses=_SHOWN),
    stopped_by_hand_at=moment("Checked off", uses=_SHOWN),
    stopped_by_hand_by=text("Checked off by", 160, uses=_SHOWN),
)

existing(
    ServiceCause,
    kind(
        "service_cause",
        "Cause",
        # a list of its own, seen through its service and this right
        read="services.service_cause.read",
        change="services.service_cause.write",
        lifecycle=_STEPS,
        sees=THROUGH_PARENT,
        parent="service_id",
        title="source_ref",
        ends=kept("Why and when a service was off."),
    ),
    service_id=link("service", "Service", uses=_PICKED),
    kind=choice("Cause", CauseKind, uses=_PICKED),
    source=choice("Said by", CauseSource, uses=_PICKED),
    source_ref=text("Reference", 160, uses=_SHOWN),
    raised_by=text("Raised by", 160, uses=_SHOWN),
    since=moment("Since", uses=_SHOWN | Use.SORT),
    planned_end=moment("Planned end", uses=_SHOWN),
    note=text("Note", uses=_SHOWN),
    lifted_at=moment("Lifted", uses=_PICKED),
)

existing(
    ServiceOutage,
    kind(
        "service_outage",
        "Service outage",
        read="services.service_outage.read",
        change="services.service_outage.write",
        lifecycle=none("named and ended by the outage it belongs to"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="said",
        shown=(
            shown_to(
                CUSTOMER,
                fields=("said", "started_at", "ended_at"),
                account="customer_id",
                needs="services",
                area="help",
            ),
        ),
        ends=kept("Why and when a service was off."),
    ),
    incident_id=reference(
        "Outage record",
        why="the outage as whoever keeps outages names it",
        uses=_PICKED,
    ),
    service_id=link("service", "Service", uses=_PICKED),
    customer_id=link_outside(
        "customers",
        "customer",
        "Customer",
        prerequisite=CUSTOMER_CATALOG,
        uses=_PICKED,
    ),
    summary=text("What happened", 240, uses=_SHOWN | Use.SEARCH),
    said=text("Outage", 240, uses=_SHOWN),
    started_at=moment("Since", uses=_PICKED | Use.SORT),
    ended_at=moment("Ended", uses=_PICKED),
)

__all__ = ["ACCEPT", "CONTROL", "OVERRIDE", "READ", "WRITE"]
