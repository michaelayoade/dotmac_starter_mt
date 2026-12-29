"""An order that had a number somewhere else, as a purchase order from a file
does: the number is kept, once among the supplier's orders that still stand.

Such an order brings only what is still to come. No line is given a figure for
what was received or billed before: the line orders the rest, and the figures
of the old order stand in words on the order.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from dotmac_kernel.doctype_resource import FileRefusal, FileTaken
from dotmac_kernel.lists import ActionField, FieldErrors, ListContext
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.taken_back import ended_by_step
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_procurement import ports
from dotmac_procurement.models import PurchaseOrder
from dotmac_procurement.settings import ORDER_FILE_RECEIVED_BEFORE

#: Asked of each line of a file, beside the quantity that was ordered.
BEFORE_ASKS = (
    ActionField(
        "received_before",
        LocalizedText("procurement.field.received_before", "Received before"),
        "number",
    ),
    ActionField(
        "billed_before",
        LocalizedText("procurement.field.billed_before", "Billed before"),
        "number",
    ),
)

#: Said where a file of orders is loaded: the two things no file brings.
FILE_NOTES = (
    LocalizedText(
        "procurement.file.contract_rest",
        "Enter a contract with what is left of its value.",
    ),
    LocalizedText(
        "procurement.file.old_advances",
        "Enter old advances to suppliers separately.",
    ),
)

OLD_NUMBER_TAKEN = LocalizedText(
    "procurement.old_number.taken",
    "An order of this supplier that still stands has this old number",
)


def check_old_number(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """Asked wherever a person makes or changes an order."""
    if not {"old_number", "supplier_party_id"} & set(values):
        return
    row = ctx.db.get(PurchaseOrder, record_id)
    old = values.get("old_number", getattr(row, "old_number", None))
    if not old:
        return
    supplier = values.get("supplier_party_id", getattr(row, "supplier_party_id", None))
    other = ctx.db.scalar(
        select(PurchaseOrder.id)
        .where(
            PurchaseOrder.tenant_id == ctx.tenant_id,
            PurchaseOrder.old_number == old,
            PurchaseOrder.supplier_party_id == supplier,
            PurchaseOrder.status != "cancelled",
            PurchaseOrder.id != record_id,
        )
        .limit(1)
    )
    if other is not None:
        raise FieldErrors({"old_number": OLD_NUMBER_TAKEN})


def _figure(said: Any) -> Decimal | None:
    """A cell as a number; nought when empty, None when it is none."""
    try:
        found = Decimal(str(said or "0").strip() or "0")
    except InvalidOperation:
        return None
    return found if found.is_finite() else None


def _plain(number: Decimal) -> str:
    return f"{number.normalize():f}"


def open_rest(
    ctx: ListContext,
    order: Mapping[str, Any],
    lines: Sequence[tuple[str, Mapping[str, Any]]],
) -> FileRefusal | FileTaken:
    """The order as it is made: each line orders what was not received before,
    and a line with nothing left is not made."""
    if not lines:
        return FileRefusal("no_line", "An order has a line or more")
    partly = resolve(ctx.db, ORDER_FILE_RECEIVED_BEFORE, tenant_id=ctx.tenant_id)
    made: list[Mapping[str, str] | None] = []
    said = [
        f"The rest of old order {order.get('old_number', '')}.",
        # neither comes with the file: both are entered by a person
        "Enter a contract with what is left of its value, and an old advance "
        "to the supplier separately: the file brings neither.",
    ]
    for at, (_, line) in enumerate(lines):
        # an empty cell is not nought: goods already paid would be booked again
        for name in ("received_before", "billed_before"):
            if not str(line.get(name) or "").strip():
                return FileRefusal(
                    "before_not_said",
                    "Say received before and billed before; 0 where nothing",
                    name,
                    at,
                )
        ordered = _figure(line.get("quantity_ordered"))
        received = _figure(line.get("received_before"))
        billed = _figure(line.get("billed_before"))
        if ordered is None or received is None or billed is None:
            return FileRefusal("not_a_number", "Give each quantity as a number", "", at)
        if ordered <= 0 or received < 0 or billed < 0:
            return FileRefusal(
                "quantities",
                "A line was ordered above nought; received and billed not below",
                "quantity_ordered",
                at,
            )
        if received != billed:
            return FileRefusal(
                "received_billed_differ",
                "Received before and billed before differ: this order is not "
                "taken from a file",
                "billed_before",
                at,
            )
        if received > ordered:
            return FileRefusal(
                "over_received",
                "More was received before than ordered",
                "received_before",
                at,
            )
        if received and not partly:
            return FileRefusal(
                "received_before_off",
                "Orders partly received before are not taken from a file here",
                "received_before",
                at,
            )
        rest = ordered - received
        tax = _figure(line.get("tax_amount"))
        if received and rest and tax != 0:
            return FileRefusal(
                "tax_of_the_rest",
                "A partly received line brings no tax amount: enter it on the draft",
                "tax_amount",
                at,
            )
        said.append(
            f"{line.get('description', '')}: {_plain(ordered)} ordered, "
            f"{_plain(received)} received and billed before, "
            f"{_plain(rest)} on this order."
            + (
                " No tax is given for this rest: enter it on the draft."
                if received and rest
                else ""
            )
        )
        kept = {
            name: value
            for name, value in line.items()
            if name not in ("received_before", "billed_before")
        }
        made.append({**kept, "quantity_ordered": _plain(rest)} if rest else None)
    if not any(made):
        return FileRefusal(
            "nothing_left",
            "All of this order was received and billed before: nothing is left",
        )
    return FileTaken(dict(order), made, {"old_order_figures": "\n".join(said)})


def _held(ctx: ListContext, record_id: UUID) -> str:
    """Bills, advances and contractor's papers point at an order without a key
    of the database: whoever holds them is asked, as cancelling asks."""
    named = ports.holders(ctx.db, ctx.tenant_id, record_id)
    return f"Already used ({', '.join(named)})." if named else ""


ORDER_TAKEN_BACK = ended_by_step(
    "cancel",
    "Cancelled",
    "Correct or cancel an order on its own page.",
    done=lambda order: order.status == "cancelled",
    draft=lambda order: order.status == "draft",
    stands=_held,
)


__all__ = [
    "BEFORE_ASKS",
    "OLD_NUMBER_TAKEN",
    "ORDER_TAKEN_BACK",
    "check_old_number",
    "open_rest",
]
