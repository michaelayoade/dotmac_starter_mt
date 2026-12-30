"""The change request, said beside its table. A customer sends their own, reads
the price and agrees or drops it; staff do the same by the same commands."""

from __future__ import annotations

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    action,
    choice,
    day,
    existing,
    kept,
    kind,
    lets_go,
    link_outside,
    moment,
    shown_to,
    steps,
    text,
)
from dotmac_kernel.suggestions import suggested
from dotmac_kernel.web_surfaces import CUSTOMER

from dotmac_service_changes.contracts import ServiceChangeStatus
from dotmac_service_changes.models import CUSTOMER_CATALOG, ServiceChangeRequest
from dotmac_service_changes.picks import area_choices

READ = "service_changes.change_request.read"
WRITE = "service_changes.change_request.write"
CONFIRM = "service_changes.change_request.confirm"
#: Held by nobody: an agreed change is carried out by the job on its day.
APPLY = "service_changes.change_request.apply"

_SHOWN = Use.LIST | Use.PAGE | Use.FILE
_PICKED = _SHOWN | Use.FILTER

existing(
    ServiceChangeRequest,
    kind(
        "change_request",
        "Change request",
        read=READ,
        change=WRITE,
        ends=kept("What a customer asked for, what was agreed and when."),
        lifecycle=steps(
            "status",
            start="PENDING",
            actions=(
                action(
                    "confirm",
                    "Confirm the change",
                    right=CONFIRM,
                    from_states=("PENDING",),
                    to="APPROVED",
                    ask={"agreed": text("You agree to", 255)},
                    start={"agreed": "price_said"},
                    undone_by="cancel",
                ),
                action(
                    "reprice",
                    "Show today's price",
                    right=CONFIRM,
                    from_states=("PENDING",),
                    undone_by=(
                        "can't be undone, because it is priced again the same "
                        "way while it is pending"
                    ),
                ),
                action(
                    "confirm_outside",
                    "Agree beyond the portal's limit",
                    right=CONFIRM,
                    from_states=("PENDING",),
                    to="APPROVED",
                    reason=True,
                    ask={"agreed": text("You agree to", 255)},
                    start={"agreed": "price_said"},
                    undone_by="cancel",
                ),
                # a typed address with no area waits for this
                action(
                    "set_area",
                    "Set the area",
                    right=WRITE,
                    from_states=("PENDING",),
                    ask={"area": suggested("Area", of=area_choices)},
                    undone_by=(
                        "can't be undone, because the right area is set the "
                        "same way while it is pending"
                    ),
                ),
                lets_go(
                    action(
                        "refuse",
                        "Refuse",
                        right=CONFIRM,
                        from_states=("PENDING",),
                        to="REJECTED",
                        reason=True,
                        undone_by="can't be undone, because a new request is made",
                    )
                ),
                action(
                    "make_visit",
                    "Make the visit",
                    right=WRITE,
                    from_states=("APPROVED",),
                    undone_by=(
                        "can't be undone, because the visit it makes is "
                        "cancelled on the visit itself"
                    ),
                ),
                action(
                    "installed_on",
                    "Installed on",
                    right=CONFIRM,
                    from_states=("APPROVED",),
                    ask={"installed_day": day("Installed on")},
                    undone_by=(
                        "can't be undone, because it records the day the "
                        "installation was done"
                    ),
                ),
                lets_go(
                    action(
                        "cancel",
                        "Cancel the request",
                        right=WRITE,
                        from_states=("PENDING", "APPROVED"),
                        to="CANCELLED",
                        follows=("payment_lapsed", "replaced", "holder_changed"),
                        undone_by="can't be undone, because a new request is made",
                    )
                ),
                action(
                    "apply",
                    "Carry out",
                    right=APPLY,
                    from_states=("APPROVED",),
                    to="APPLIED",
                    follows=("day_came",),
                    undone_by=(
                        "can't be undone, because the change is carried out; a new"
                        " request changes it back"
                    ),
                ),
            ),
            running=("PENDING", "APPROVED"),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="label",
        shown=(
            shown_to(
                CUSTOMER,
                fields=(
                    "label",
                    "service_said",
                    "status",
                    "requested_offer_reference",
                    "target_location_reference",
                    "target_address_id",
                    "proposed_address",
                    "proposed_area_id",
                    "price_said",
                    "stands",
                    "requested_at",
                    "effective_from",
                ),
                account="customer_id",
                actions=("confirm", "reprice", "cancel"),
                creates=(
                    "service_said",
                    "requested_offer_reference",
                    "target_address_id",
                    "proposed_address",
                    "proposed_area_id",
                ),
                needs="requests",
                acting={"create": "requests", "cancel": "requests"},
                starts_on=("create", "confirm", "reprice"),
                always=("cancel",),
                area="service",
                waits_for=("confirm",),
            ),
        ),
        never_from_file="It changes a running service and what is charged.",
    ),
    forms=True,
    private=(
        "subject_reference",
        "confirmation_key",
        "change_type",
        "execution_state",
        "current_offer_reference",
        "decided_at",
        "decided_by",
        "rationale",
        "settled_at",
        "service_id",
    ),
    label=text("Service", 160, uses=_SHOWN),
    customer_id=link_outside(
        "customers",
        "customer",
        "Customer",
        prerequisite=CUSTOMER_CATALOG,
        uses=_PICKED | Use.CREATE,
    ),
    service_said=text("Which service (number or name)", 160, uses=_SHOWN | Use.CREATE),
    requested_offer_reference=text("New plan or add-on", 160, uses=_SHOWN | Use.CREATE),
    target_location_reference=text("New address", 160, uses=_SHOWN),
    target_address_id=link_outside(
        "customers",
        "address",
        "One of your addresses",
        prerequisite=CUSTOMER_CATALOG,
        uses=_SHOWN,
    ),
    proposed_address=text("Or an address we don't have yet", 200, uses=_SHOWN),
    # empty: the customer does not know; staff say it before anything goes on
    # a place's id, picked from the list and checked when saved
    proposed_area_id=text("Area of the new address", 36, uses=_SHOWN),
    status=choice("Status", ServiceChangeStatus, uses=_PICKED),
    price_said=text("Price", 255, uses=_SHOWN),
    coverage_said=text("Coverage at the new address", 255, uses=_SHOWN),
    stands=text("Where it stands", 255, uses=_SHOWN),
    requested_at=moment("Asked", uses=_PICKED | Use.SORT),
    effective_from=moment("Starts", uses=_PICKED),
)

__all__ = ["CONFIRM", "READ", "WRITE"]
