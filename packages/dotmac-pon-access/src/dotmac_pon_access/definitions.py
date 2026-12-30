"""Customer devices (ONTs).

Said beside the tables that exist (``doctype.existing``): lists and record
pages come from here. Records are made and changed by this module's commands,
a form, the API or an import writes them only through them.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import record_kind
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.dataset_query import among, computed
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    choice,
    day,
    existing,
    flag,
    kind,
    link,
    moment,
    none,
    reference,
    removed_only,
    retired_by_word,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    FilterSpec,
    ListContext,
    Worked,
)
from dotmac_kernel.needs import must
from dotmac_kernel.page_lookups import record_title
from dotmac_kernel.records import RelationSpec
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_pon_access import grounds, service
from dotmac_pon_access.contracts import AdmitOnt, Owner, RegisterOlt, RegisterPonPort
from dotmac_pon_access.ends import (
    BRING_BACK_OLT,
    BRING_BACK_PON_PORT,
    RETIRE_OLT,
    RETIRE_PON_PORT,
)
from dotmac_pon_access.fibre_end import SET_FIBRE_END
from dotmac_pon_access.found import admit_found
from dotmac_pon_access.jobs import ENDED_SERVICES_POINT
from dotmac_pon_access.models import FoundOnt, Olt, Ont, PonPort
from dotmac_pon_access.visits import device_recorded, visit_service

_SHOWN: Final = Use.LIST | Use.PAGE
_NAMED: Final = _SHOWN | Use.SEARCH
_PICKED: Final = _SHOWN | Use.FILTER
_PAGE: Final = Use.PAGE
_MADE: Final = Use.CREATE
_EDIT: Final = Use.CREATE | Use.CHANGE

# These modules keep their own event tables; no second history.
audited(record=False)(Olt)
audited(record=False)(PonPort)
audited(record=False)(Ont)
audited(record=False)(FoundOnt)
existing(
    Olt,
    kind(
        "olt",
        "OLT",
        read="pon_access.olt.read",
        change="pon_access.olt.change",
        ends="retired_on",
        lifecycle=none("registered by command"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        plural="OLTs",
    ),
    forms=True,
    name=text("Name", 160, uses=_NAMED | _EDIT),
    code=text("Code", 80, uses=_NAMED | _MADE),
    vendor_family=text("Maker", 120, uses=_PICKED | _MADE),
    management_ref=text("Management reference", 200, uses=_PAGE | _MADE),
    node_ref=text("Network device", 200, uses=_PAGE | _MADE),
    state=text("Status", 24, uses=_PICKED),
    retired_on=day("Retired on", uses=_PICKED, ends=True),
)

existing(
    PonPort,
    kind(
        "pon_port",
        "PON port",
        read="pon_access.pon_port.read",
        change="pon_access.pon_port.change",
        ends="retired_on",
        lifecycle=none("registered by command"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="label",
        plural="PON ports",
    ),
    forms=True,
    label=text("Label", 120, uses=_NAMED | _EDIT),
    olt_id=link("olt", "OLT", uses=_PICKED | _MADE),
    slot=whole("Slot", uses=_SHOWN | _MADE),
    port=whole("Port", uses=_SHOWN | _MADE),
    capacity=whole("Capacity", uses=_PAGE | _MADE),
    # typed without a chosen end: read, and listed for a person to set
    fiber_endpoint_ref=text("Cable end", 200, uses=_PICKED),
    retired_on=day("Retired on", uses=_PICKED, ends=True),
)

# a scrapped device is offered for nothing new
retired_by_word(Ont.__table__, "state", "retired")
existing(
    Ont,
    kind(
        "customer_device",
        "Customer device",
        read="pon_access.customer_device.read",
        change="pon_access.customer_device.change",
        ends="retired_on",
        lifecycle=none("moved by admission and commissioning"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="serial_number",
        plural="Customer devices",
        must=(
            must(
                "pon_port_id",
                when=(("device_kind", "is", "ont"),),
                checked_in_code=True,
            ),
            must(
                "registration_ref",
                when=(("device_kind", "is", "ont"),),
                checked_in_code=True,
            ),
        ),
        same_record=("serial_number",),
    ),
    forms=True,
    serial_number=text("Serial number", 160, uses=_NAMED | _MADE),
    device_kind=text("Kind", 16, uses=_PICKED | _MADE),
    pon_port_id=link("pon_port", "PON port", uses=_PICKED | _MADE),
    vendor_family=text("Maker", 120, uses=_PICKED | _EDIT),
    state=text("Status", 24, uses=_PICKED),
    registration_ref=text("Number on the OLT", 240, uses=_PAGE | _MADE),
    commissioned_profile_code=text("Profile", 120, uses=_PAGE),
    admitted_at=moment("Admitted", uses=_PAGE),
    commissioned_at=moment("Installed", uses=_PAGE),
    service_ended_at=moment("Service ended", uses=_PICKED | Use.SORT),
    owner=choice("Whose it is", Owner, uses=_PICKED | _EDIT),
    due_back_since=moment("Has to come back since", uses=_PICKED | Use.SORT),
    due_back_from=text("From service", 200, uses=Use.FILE),
    to_charge=flag("To be charged for", False, uses=_PICKED),
    old_device_said=text("What the visit said", 16, uses=_PICKED),
    charged_at=moment("Charged", uses=_PICKED | Use.SORT),
    charge_taken_back_at=moment("Charge taken back", uses=_PAGE),
    retired_on=day("Retired on", uses=_PICKED, ends=True),
    visit_id=reference(
        "Visit",
        why="the visit it was installed or swapped on",
        of="work_orders.visit",
        kept="visit_name",
        uses=_PAGE | _EDIT,
    ),
    visit_name=text("Visit", 200, uses=Use.LIST),
    order_id=reference(
        "Order",
        why="the order it was given on",
        of="sales.order",
        kept="order_name",
        uses=_PAGE | _EDIT,
    ),
    order_name=text("Order", 80, uses=Use.LIST),
)


existing(
    FoundOnt,
    kind(
        "found_device",
        "Device seen on an OLT",
        read="pon_access.found_device.read",
        change="pon_access.found_device.change",
        ends=removed_only("its OLT no longer reports it and nobody took it in"),
        lifecycle=none("as the OLT last reported it"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="serial_number",
        plural="Devices seen on OLTs",
    ),
    forms=True,
    serial_number=text("Serial number", 160, uses=_NAMED),
    olt_id=link("olt", "OLT", uses=_PICKED),
    port=text("Port on the OLT", 40, uses=_SHOWN),
    maker=text("Maker", 120, uses=_PICKED),
    seen_at=moment("Seen", uses=_SHOWN | Use.SORT),
    state=text("Status", 16, uses=_PICKED),
)


def _make_olt(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    command = RegisterOlt(
        values["code"],
        values["name"],
        values["management_ref"],
        values["vendor_family"],
        ("pon",),
        values.get("node_ref"),
    )
    return service.register_olt(ctx.db, tenant_id=ctx.tenant_id, command=command).id


def _make_pon_port(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    command = RegisterPonPort(
        values["olt_id"],
        values["slot"],
        values["port"],
        values["label"],
        values["capacity"],
    )
    made = service.register_pon_port(ctx.db, tenant_id=ctx.tenant_id, command=command)
    return made.id


_CAME_FROM: Final = ("visit_id", "visit_name", "order_id", "order_name")


def _make_device(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    made = _admit(ctx, values)
    said = (*_CAME_FROM, "owner")
    if named := {k: values[k] for k in said if values.get(k) is not None}:
        service.revise(
            ctx.db,
            tenant_id=ctx.tenant_id,
            model=Ont,
            record_id=made,
            changes=named,
        )
    device_recorded(ctx.db, ctx.tenant_id, made)
    return made


def _admit(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    device_kind = values.get("device_kind") or "ont"
    if device_kind != "ont":
        return service.add_customer_device(
            ctx.db,
            tenant_id=ctx.tenant_id,
            device_kind=device_kind,
            serial_number=values["serial_number"],
            vendor_family=values["vendor_family"],
            observed_at=ctx.now,
        )
    if not values.get("pon_port_id") or not values.get("registration_ref"):
        raise service.PonAccessError("an ONT needs its PON port and number")
    command = AdmitOnt(
        serial_number=values["serial_number"],
        vendor_family=values["vendor_family"],
        pon_port_id=values["pon_port_id"],
        registration_ref=values["registration_ref"],
        observed_at=ctx.now,
    )
    return service.admit_ont(ctx.db, tenant_id=ctx.tenant_id, command=command).id


def _change(model: type) -> Any:
    def change(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        service.revise(
            ctx.db,
            tenant_id=ctx.tenant_id,
            model=model,
            record_id=record_id,
            changes=values,
        )

    return change


def _words(code: str, said: str) -> LocalizedText:
    return LocalizedText(f"pon_access.{code}", said)


_NOT_WITH: Final = _words("refused.not_with", "This device isn't with a customer.")
_STILL_WITH: Final = _words(
    "refused.still_with", "Take it off its customer's service first."
)
_NOT_BACK: Final = _words(
    "refused.not_back", "Receive it back first, or record it as lost."
)
#: The right the stock module asks for booking, checked before it is asked.
_BOOK_STOCK: Final = "inventory.stock_movement.book"
_BOTH_OR_NEITHER: Final = _words(
    "refused.both_or_neither", "Say both the condition and the store, or neither."
)
_NO_STOCK_RIGHT: Final = _words(
    "refused.no_stock_right", "Booking stock needs the right to book stock."
)
_SAY_CONDITION: Final = _words(
    "refused.say_condition",
    "Stock waits for this device: say its condition and the store.",
)
_LOST_NEEDS_STOCK: Final = _words(
    "refused.lost_needs_stock",
    "Stock has this device as lost: somebody who books stock receives it.",
)
_NOT_TAKEN_OFF: Final = _words(
    "refused.not_taken_off", "This device was not taken off service."
)
_NOT_WAITING: Final = _words(
    "refused.not_waiting", "This device is not waiting to be looked at."
)
_STILL_OWED: Final = _words(
    "refused.still_owed",
    "It still has to come back: receive it, or say it is not coming back.",
)
_NOT_OWED: Final = _words("refused.not_owed", "This device does not have to come back.")
_NO_CHARGE: Final = _words(
    "refused.no_charge", "There is nothing to do with a charge for this device."
)
_CHARGE: Final = "pon_access.customer_device.charge"
_CANNOT: Final = _words("refused.cannot", "That can't be done for this device now.")
_PORT_RETIRED: Final = _words("refused.port_retired", "Bring its PON port back first.")
_WHY: Final = ActionField(
    "why", _words("ask.why", "Reason"), "textarea", required=True, max_length=240
)
#: Moves a customer's device and with it a reset: a right of its own.
HAND_OUT: Final = "pon_access.customer_device.hand_over"


_HAS_DEVICE: Final = _words(
    "refused.has_device", "This service has a device already: swap it instead."
)
_SERVICE_ENDED: Final = _words("refused.service_ended", "This service has ended.")
_NOT_CLEAR: Final = _words(
    "refused.not_clear",
    "This device can't be given yet: record it as received back and see its "
    "reset confirmed first.",
)


def _services_kept(ctx: ListContext) -> bool:
    """Whether something keeps services here, so that one can be picked."""
    try:
        return bool(active_contributions(ENDED_SERVICES_POINT))
    except ContributionError:
        return False


def _may_give(ctx: ListContext) -> bool:
    """A service is picked from those this person reads."""
    return _services_kept(ctx) and ctx.can("services.service.read")


_OTHER_VISIT: Final = _words(
    "refused.other_visit", "The visit was for another service."
)


def _service_facts(ctx: ListContext, ref: str) -> Any:
    """``(references of the service, customer, address, device typed on it)``
    as whoever keeps the services says it, or None."""
    for entry in active_contributions(ENDED_SERVICES_POINT):
        said = getattr(entry.target, "facts", None)  # type: ignore[attr-defined]
        found = None if said is None else said(ctx.db, ctx.tenant_id, ref)
        if found is not None:
            return found
    return None


def _chosen(ctx: ListContext, values: Mapping[str, Any]) -> tuple[str, Any, Any]:
    """The service and visit named, checked; the service's facts."""
    ref = str(values["service"])
    if record_title(ctx, "services.service", ref) is None:
        raise ActionRefused(_CANNOT)
    visit = _visit_of(ctx, values.get("visit"))
    facts = _service_facts(ctx, ref)
    if visit:
        named = visit_service(ctx.db, ctx.tenant_id, visit["visit_id"])
        if named and named not in (facts[0] if facts else (ref,)):
            raise ActionRefused(_OTHER_VISIT)
    return ref, visit, facts


def _whose_service(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    """Shown before the press: whose service it is, and what was typed on it."""
    _, _, facts = _chosen(ctx, values)
    rows = []
    if facts is not None:
        _, customer, address, typed = facts
        name = record_title(ctx, "customers.customer", customer) if customer else None
        rows = [("Customer", name or "-")]
        if ctx.can("customers.read"):
            rows.append(("Address", address or "-"))
        if typed:
            rows.append(("Device named on the service now", typed))
    return Worked(columns=("", ""), rows=tuple(rows))


def _give(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    ref, visit, _ = _chosen(ctx, values)
    confirm_worked()  # the device is held by the version check
    try:
        service.give_to_service(
            ctx.db,
            tenant_id=ctx.tenant_id,
            ont_id=record_id,
            service_ref=ref,
            now=ctx.now,
        )
    except service.HasADevice:
        raise ActionRefused(_HAS_DEVICE) from None
    except service.ServiceEnded:
        raise ActionRefused(_SERVICE_ENDED) from None
    except service.NotCleared:
        raise ActionRefused(_NOT_CLEAR) from None
    except ValueError:
        raise ActionRefused(_CANNOT) from None
    if visit:
        service.revise(
            ctx.db,
            tenant_id=ctx.tenant_id,
            model=Ont,
            record_id=record_id,
            changes=visit,
        )


def _do(command: Callable[[], object]) -> None:
    try:
        command()
    except service.NotWithCustomer:
        raise ActionRefused(_NOT_WITH) from None
    except service.NotReceivedBack:
        raise ActionRefused(_NOT_BACK) from None
    except service.StillWithCustomer:
        raise ActionRefused(_STILL_WITH) from None
    except service.PortRetired:
        raise ActionRefused(_PORT_RETIRED) from None
    except service.NothingToLookAt:
        raise ActionRefused(_NOT_WAITING) from None
    except ValueError:
        raise ActionRefused(_CANNOT) from None


def _take_off(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _do(
        lambda: service.take_back_ont(
            ctx.db,
            tenant_id=ctx.tenant_id,
            ont_id=record_id,
            reason=values["why"],
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    )


def _stock() -> Any:
    """Whatever takes a device back onto its shelves, or None."""
    try:
        entries = active_contributions(service.DEVICE_STOCK)
    except ContributionError:
        return None
    return entries[0].target if entries else None  # type: ignore[attr-defined]


def _books_stock(ctx: ListContext) -> bool:
    return _stock() is not None and ctx.can(_BOOK_STOCK)


def _books_no_stock(ctx: ListContext) -> bool:
    return not _books_stock(ctx)


def _receive_into_stock(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """Received back, and onto a shelf in the same save. A device of ours that
    stock waits for (out, or lost) needs its condition and store, so it doesn't
    stay so after it came in; one stock doesn't wait for needs neither."""
    found, into = values.get("found"), values.get("into")
    if bool(found) != bool(into):
        raise ActionRefused(_BOTH_OR_NEITHER)
    if found and not _books_stock(ctx):
        raise ActionRefused(_NO_STOCK_RIGHT)
    if not found and _stock_waits(ctx, record_id):
        raise ActionRefused(_SAY_CONDITION)
    with conflict_savepoint(ctx.db):
        _receive_back(ctx, record_id, values)
        if found:
            row = ctx.db.get(Ont, record_id)
            _stock().take_back(
                ctx, row.serial_number, {"found": str(found), "into": str(into)}
            )
            if row.owner == Owner.SOLD.value:
                row.owner = None  # bought back: on our shelf, ours again


def _stock_waits(ctx: ListContext, record_id: UUID) -> str:
    """ "out" or "lost" where stock waits for this device of ours; else empty.
    One the customer bought or brought comes in without going onto a shelf."""
    stock, row = _stock(), ctx.db.get(Ont, record_id)
    if stock is None or row is None or row.tenant_id != ctx.tenant_id:
        return ""
    waits = stock.expects(ctx.db, ctx.tenant_id, row.serial_number)
    owner = service.whose(ctx.db, ctx.tenant_id, row.serial_number)
    return waits if waits == "lost" or owner is Owner.LENT else ""


def _receive_unbooked(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """For who books no stock: a lost piece waits for somebody who does."""
    if _stock_waits(ctx, record_id) == "lost":
        raise ActionRefused(_LOST_NEEDS_STOCK)
    _receive_back(ctx, record_id, values)


def _receive_back(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        service.receive_ont_back(
            ctx.db,
            tenant_id=ctx.tenant_id,
            ont_id=record_id,
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    except service.StillWithCustomer:
        raise ActionRefused(_STILL_WITH) from None
    except ValueError:
        raise ActionRefused(_NOT_TAKEN_OFF) from None


def _retire(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        service.retire_ont(
            ctx.db,
            tenant_id=ctx.tenant_id,
            ont_id=record_id,
            reason=values["why"],
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    except service.StillWithCustomer:
        raise ActionRefused(_STILL_WITH) from None
    except service.StillOwed:
        raise ActionRefused(_STILL_OWED) from None
    except ValueError:
        raise ActionRefused(_CANNOT) from None


def _correct(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _do(
        lambda: service.correct_ont_assignment(
            ctx.db,
            tenant_id=ctx.tenant_id,
            ont_id=record_id,
            service_subject_ref=values["to_service"],
            assignment_ref=values["to_assignment"],
            reason=values["why"],
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    )


def _not_coming_back(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    try:
        # whoever may hand devices over says it: no right of Stock's (D-1348)
        service.not_coming_back(
            ctx,
            ont_id=record_id,
            reason=values["why"],
            proof=grounds.pressed(record_id),
        )
    except service.NothingOwed:
        raise ActionRefused(_NOT_OWED) from None


def _charge(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        service.charge_for(ctx, ont_id=record_id)
    except service.NothingToCharge:
        raise ActionRefused(_NO_CHARGE) from None


def _no_charge(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        service.nothing_to_charge(ctx, ont_id=record_id)
    except service.NothingToCharge:
        raise ActionRefused(_NO_CHARGE) from None


def _take_charge_back(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    try:
        service.take_charge_back(ctx, ont_id=record_id)
    except service.NothingToCharge:
        raise ActionRefused(_NO_CHARGE) from None


def _looked_at(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _do(lambda: service.cleared_by_hand(ctx, ont_id=record_id, reason=values["why"]))


def _visit_of(ctx: ListContext, value: object) -> dict[str, Any]:
    """The visit a question named, and its name; nothing when none was named."""
    if not value:
        return {}
    name = record_title(ctx, "work_orders.visit", str(value))
    if name is None:
        raise ActionRefused(_CANNOT)
    return {"visit_id": UUID(str(value)), "visit_name": name[:200]}


def _swap(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    visit = _visit_of(ctx, values.get("visit"))

    def swap() -> None:
        made = service.swap_device(
            ctx.db,
            tenant_id=ctx.tenant_id,
            old_id=record_id,
            serial_number=values["replacement"],
            reason=values["why"],
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
        if visit:
            service.revise(
                ctx.db,
                tenant_id=ctx.tenant_id,
                model=Ont,
                record_id=made.id,
                changes=visit,
            )

    _do(swap)


#: The right of a device change, which restarts and looking ask too.
_DEVICE_ACT: Final = "network_control.device_change.change"


class _Holders:
    """The one choice of the customer box: whose device this record is."""

    def __init__(self, record_id: str = "") -> None:
        self.record_id = record_id

    def for_record(self, ctx: ListContext, record_id: str) -> _Holders:
        return _Holders(record_id)

    def __call__(self, ctx: ListContext) -> list[tuple[str, str]]:
        if not self.record_id:
            return []
        return [service.device_holder(ctx, ont_id=UUID(self.record_id))]

    def named(self, ctx: ListContext, values: Sequence[str]) -> list[tuple[str, str]]:
        return [said for said in self(ctx) if said[0] in values]

    def find(self, ctx: ListContext, words: str) -> list[tuple[str, str]]:
        return self(ctx)

    def more(self, ctx: ListContext) -> bool:
        return False


def _restart(what: str) -> Callable[..., None]:
    def restart(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        service.restart_device(ctx, ont_id=record_id, what=what, values=values)

    return restart


def _reset_shows(ctx: ListContext, record_id: Any) -> list[tuple[Any, str]]:
    """The device the question is about; whose it is stands in its box."""
    row = ctx.db.get(Ont, UUID(str(record_id)))
    if row is None or row.tenant_id != ctx.tenant_id:
        return []
    return [(_words("shown.device", "Device"), row.serial_number)]


def _device_action(
    code: str, label: str, command: Callable[..., None], **more: Any
) -> Any:
    return record_kind.action(
        code,
        _words(f"action.{code}", label),
        "pon_access.customer_device.change",
        command,
        refusals=(_CANNOT,),
        when=lambda ctx: ctx.can(_DEVICE_ACT),
        **more,
    )


def _scrap(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _do(
        lambda: service.scrap_ont(
            ctx.db,
            tenant_id=ctx.tenant_id,
            ont_id=record_id,
            reason=values["why"],
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    )


def _lose(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _do(
        lambda: service.lose_ont(
            ctx.db,
            tenant_id=ctx.tenant_id,
            ont_id=record_id,
            reason=values["why"],
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    )


def _unscrap(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _do(
        lambda: service.unscrap_ont(
            ctx.db,
            tenant_id=ctx.tenant_id,
            ont_id=record_id,
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    )


_SCRAP_ACTIONS: Final = (
    record_kind.action(
        "scrap",
        _words("action.scrap", "Mark as scrapped"),
        "pon_access.customer_device.change",
        _scrap,
        ask=(_WHY,),
        refusals=(_STILL_WITH, _NOT_BACK, _CANNOT),
        confirm=_words("confirm.scrap", "This device will not be used again?"),
    ),
    record_kind.action(
        "lose",
        _words("action.lose", "Record as lost"),
        "pon_access.customer_device.change",
        _lose,
        ask=(_WHY,),
        refusals=(_CANNOT,),
        confirm=_words("confirm.lose", "This device is not coming back?"),
    ),
    record_kind.action(
        "unscrap",
        _words("action.unscrap", "Not scrapped or lost after all"),
        "pon_access.customer_device.change",
        _unscrap,
        refusals=(_CANNOT, _PORT_RETIRED),
        confirm=_words("confirm.unscrap", "Put this device back on record?"),
    ),
)


_DEVICE_ACTIONS: Final = (
    _device_action(
        "look_now",
        "Look now",
        lambda ctx, record_id, values: service.look_at_device(ctx, ont_id=record_id),
        confirm=_words("confirm.look_now", "Read this device again?"),
    ),
    _device_action(
        "reboot",
        "Restart",
        _restart("reboot"),
        ask=(_WHY,),
        confirm=_words("confirm.reboot", "Restart this device?"),
    ),
    _device_action(
        "factory_reset",
        "Factory reset",
        _restart("factory_reset"),
        ask=(
            ActionField(
                "customer",
                _words("ask.customer", "It is with"),
                "select",
                required=True,
                options=_Holders(),
            ),
            _WHY,
        ),
        shows=_reset_shows,
        confirm=_words("confirm.factory_reset", "Its settings are wiped. Reset it?"),
    ),
)


_HAND_OUT_ACTIONS: Final = (
    record_kind.action(
        "give",
        _words("action.give", "Give to a service"),
        HAND_OUT,
        _give,
        ask=(
            ActionField(
                "service",
                _words("ask.service", "Service"),
                "record",
                record="services.service",
                required=True,
            ),
            ActionField(
                "visit",
                _words("ask.visit", "Visit"),
                "record",
                record="work_orders.visit",
            ),
        ),
        refusals=(_HAS_DEVICE, _SERVICE_ENDED, _NOT_CLEAR, _OTHER_VISIT, _CANNOT),
        works_out=_whose_service,
        confirm=_words(
            "confirm.give", "Give this device to the service? It is lent, not sold."
        ),
        when=_may_give,
    ),
    record_kind.action(
        "take_off",
        _words("action.take_off", "Take off service"),
        HAND_OUT,
        _take_off,
        ask=(_WHY,),
        refusals=(_NOT_WITH, _CANNOT),
        confirm=_words("confirm.take_off", "Take this device off its service?"),
    ),
    record_kind.action(
        "swap",
        _words("action.swap", "Swap for another device"),
        HAND_OUT,
        _swap,
        ask=(
            ActionField(
                "replacement",
                _words("ask.replacement", "Serial number of the new device"),
                required=True,
                max_length=160,
            ),
            ActionField(
                "visit",
                _words("ask.visit", "Visit"),
                "record",
                record="work_orders.visit",
            ),
            _WHY,
        ),
        refusals=(_NOT_WITH, _CANNOT),
        confirm=_words("confirm.swap", "Take this one back and give the other?"),
    ),
    record_kind.action(
        "receive_back",
        _words("action.receive_back", "Received back"),
        HAND_OUT,
        _receive_unbooked,
        refusals=(_STILL_WITH, _NOT_TAKEN_OFF, _LOST_NEEDS_STOCK),
        confirm=_words("confirm.receive_back", "Record as received back, to be reset?"),
        bulk=True,
        when=_books_no_stock,
    ),
    # the same word to the person; the two questions only where stock can answer
    record_kind.action(
        "receive_into_stock",
        _words("action.receive_back", "Received back"),
        HAND_OUT,
        _receive_into_stock,
        ask=(
            ActionField(
                "found",
                _words("ask.condition", "Condition"),
                "record",
                record="return_condition",
            ),
            ActionField(
                "into",
                _words("ask.store", "Store"),
                "record",
                record="warehouse",
            ),
        ),
        refusals=(
            _STILL_WITH,
            _NOT_TAKEN_OFF,
            _BOTH_OR_NEITHER,
            _NO_STOCK_RIGHT,
            _SAY_CONDITION,
        ),
        confirm=_words("confirm.receive_back", "Record as received back, to be reset?"),
        bulk=True,
        when=_books_stock,
    ),
    record_kind.action(
        "not_coming_back",
        _words("action.not_coming_back", "Not coming back"),
        HAND_OUT,
        _not_coming_back,
        ask=(_WHY,),
        refusals=(_NOT_OWED,),
        confirm=_words("confirm.not_coming_back", "Write it off as not coming back?"),
    ),
    record_kind.action(
        "charge",
        _words("action.charge", "Charge for it"),
        _CHARGE,
        _charge,
        refusals=(_NO_CHARGE,),
        confirm=_words("confirm.charge", "Charge the customer for this device?"),
    ),
    record_kind.action(
        "no_charge",
        _words("action.no_charge", "Nothing to charge"),
        _CHARGE,
        _no_charge,
        refusals=(_NO_CHARGE,),
        confirm=_words("confirm.no_charge", "Take off the mark to charge for it?"),
    ),
    record_kind.action(
        "take_charge_back",
        _words("action.take_charge_back", "Take the charge back"),
        _CHARGE,
        _take_charge_back,
        refusals=(_NO_CHARGE,),
        confirm=_words("confirm.take_charge_back", "Take the charge back?"),
    ),
    record_kind.action(
        "retire",
        _words("action.retire", "Retire"),
        HAND_OUT,
        _retire,
        ask=(_WHY,),
        refusals=(_STILL_WITH, _STILL_OWED, _CANNOT),
        confirm=_words(
            "confirm.retire_device",
            "Retire this record? The serial can be admitted again later.",
        ),
    ),
    record_kind.action(
        "correct",
        _words("action.correct", "Correct the assignment"),
        HAND_OUT,
        _correct,
        ask=(
            ActionField(
                "to_service",
                _words("ask.service", "Service"),
                required=True,
                max_length=200,
            ),
            ActionField(
                "to_assignment",
                _words("ask.assignment", "Assignment"),
                required=True,
                max_length=200,
            ),
            _WHY,
        ),
        refusals=(_NOT_WITH, _CANNOT),
    ),
    record_kind.action(
        "looked_at",
        _words("action.looked_at", "Looked at and reset"),
        HAND_OUT,
        _looked_at,
        ask=(_WHY,),
        refusals=(_NOT_WAITING, _CANNOT),
        when=lambda ctx: ctx.can("network_control.device_access.clear"),
    ),
)

OLT_PART: Final = resource(
    Olt, create=_make_olt, change=_change(Olt), actions=(RETIRE_OLT, BRING_BACK_OLT)
)
PON_PORT: Final = resource(
    PonPort,
    create=_make_pon_port,
    change=_change(PonPort),
    actions=(SET_FIBRE_END, RETIRE_PON_PORT, BRING_BACK_PON_PORT),
)


def _given_on(column: str) -> Callable[[Any, str], Any]:
    def ids(scope: Any, value: str) -> Any:
        return select(Ont.id).where(
            Ont.tenant_id == scope.tenant_id, getattr(Ont, column) == UUID(value)
        )

    return ids


def _admit_found(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _do(
        lambda: admit_found(
            ctx.db,
            tenant_id=ctx.tenant_id,
            found_id=record_id,
            pon_port_id=UUID(str(values["pon_port"])),
            registration_ref=values["number"],
            now=ctx.now,
        )
    )


FOUND: Final = resource(
    FoundOnt,
    changes=False,
    actions=(
        record_kind.action(
            "admit",
            _words("action.admit", "Admit"),
            "pon_access.customer_device.change",
            _admit_found,
            ask=(
                ActionField(
                    "pon_port",
                    _words("ask.pon_port", "PON port"),
                    "record",
                    required=True,
                    record="pon_port",
                ),
                ActionField(
                    "number",
                    _words("ask.number", "Number on the OLT"),
                    required=True,
                    max_length=240,
                ),
            ),
            refusals=(_CANNOT,),
        ),
    ),
)


def _still_out(scope: Any, value: str) -> Any:
    return select(Ont.id).where(
        Ont.tenant_id == scope.tenant_id, Ont.due_back_since.is_not(None)
    )


CUSTOMER_DEVICE: Final = resource(
    Ont,
    asks_rights=rights_where_installed(
        "inventory.stock_movement.book",
        "network_control.device_access.clear",
        "network_control.device_change.change",
        # the step that gives a device to a service
        "services.service.read",
        # whose device a reset hits is named only to who sees customers
        "customers.read",
        "billing.invoice.draft",
    ),
    create=_make_device,
    change=_change(Ont),
    actions=(*_HAND_OUT_ACTIONS, *_DEVICE_ACTIONS, *_SCRAP_ACTIONS),
    saved_filters=(
        among("visit", _given_on("visit_id")),
        among("order", _given_on("order_id")),
        among("still_out", _still_out),
    ),
    filter_words=(
        FilterSpec(
            "still_out",
            _words("filter.still_out", "Has to come back"),
            options=(("yes", _words("still_out.yes", "Yes")),),
        ),
        FilterSpec(
            "visit",
            _words("filter.visit", "Visit"),
            common=False,
            record="visit",
        ),
        FilterSpec(
            "order",
            _words("filter.order", "Order"),
            common=False,
            record="order",
        ),
    ),
    computed=(
        computed(
            "hand_out",
            "Hand out",
            service.hand_out_state,
            permission="network_control.device_access.read",
        ),
        computed(
            "cable_end",
            "Cable end",
            service.cable_end,
            permission="pon_access.pon_port.read",
        ),
    ),
)

#: Declared here, so the visit and the order know nothing of devices.
RELATIONS: Final = tuple(
    RelationSpec(
        key=f"customer_devices_of_{of}",
        label=_words("relation.devices", "Customer devices"),
        of=of,
        list_code=CUSTOMER_DEVICE.data.code,
        filter=of,
        columns=("serial_number", "state"),
    )
    for of in ("visit", "order")
)

RESOURCES: Final = (OLT_PART, PON_PORT, CUSTOMER_DEVICE, FOUND)
