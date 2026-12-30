"""Arrangements on the lists: what was agreed, its parts and whether it was
kept; agreeing one from a chasing case and cancelling one. The money and the
invoices are reached through the module at ``chasing.ARRANGEMENTS_POINT``.
Organisations only."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID, uuid4

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    choice,
    existing,
    kept,
    kind,
    link,
    moment,
    none,
    quantity,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.record_kind import ActionField, action
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select
from sqlalchemy.orm import relationship

from dotmac_collections import chasing
from dotmac_collections.chasing_models import ArrangementState, ChasingCase
from dotmac_collections.models import (
    PaymentArrangement,
    PaymentArrangementInstallment,
)

_SHOWN = Use.LIST | Use.PAGE | Use.FILE
AGREE = "collections.arrangement.agree"
CANCEL = "collections.arrangement.cancel"
CANCELLED_EVENT = "collections.arrangement.cancelled"

# The history sees a part that would go with its arrangement: nothing may leave
# by the database alone.
PaymentArrangement.parts = relationship(
    PaymentArrangementInstallment, cascade="all, delete-orphan"
)
existing(
    PaymentArrangement,
    kind(
        "payment_arrangement",
        "Payment arrangement",
        plural="Payment arrangements",
        no_own_fields="what is owed",
        read="collections.arrangement.read",
        change="collections.arrangement.change",
        title="subject_ref",
        sees=EVERYONE_WITH_THE_RIGHT,
        no_import="An arrangement is agreed on named invoices.",
        lifecycle=none("Its state is moved by the arrangement service."),
        ends=kept("Agreed terms of payment."),
    ),
    subject_ref=text("Account reference", 255, uses=_SHOWN | Use.SEARCH),
    currency=text("Currency", 3, uses=_SHOWN),
    lifecycle=choice("State", ArrangementState, uses=_SHOWN | Use.FILTER),
    proposed_at=moment("Proposed", uses=_SHOWN | Use.SORT),
    accepted_at=moment("Agreed", uses=_SHOWN | Use.SORT | Use.FILTER),
)
existing(
    PaymentArrangementInstallment,
    kind(
        "payment_arrangement_part",
        "Part of an arrangement",
        plural="Parts of arrangements",
        no_own_fields="what is owed",
        read="collections.arrangement.read",
        change="collections.arrangement.change",
        title="ordinal",
        sees=THROUGH_PARENT,
        no_import="Parts are agreed with their arrangement.",
        lifecycle=none("A part is as it was agreed."),
        parent="arrangement_id",
        numbered=True,
        line="ordinal",
        ends=kept("The parts that were agreed."),
    ),
    arrangement_id=link("payment_arrangement", "Arrangement", uses=_SHOWN),
    ordinal=whole("Part", uses=_SHOWN),
    amount=quantity("Amount", uses=_SHOWN),
    due_at=moment("Due", uses=_SHOWN),
)

_NOT_MADE = LocalizedText(
    "collections.arrangement.not_made",
    "Not agreed: check the parts add up to what is still owed on the invoices, "
    "each on a later day",
)
_BAD_PARTS = LocalizedText(
    "collections.arrangement.bad_parts",
    "Write one part on each line: the date (2027-01-31), then the amount",
)
_NO_INVOICE = LocalizedText(
    "collections.arrangement.no_invoice", "No such overdue invoice on this account"
)
_ENDED = LocalizedText(
    "collections.arrangement.ended", "Only an agreed arrangement can be cancelled"
)


def parse_parts(written: str) -> tuple[tuple[date, Decimal], ...]:
    """One ``date amount`` on each line."""
    parts = []
    for line in written.splitlines():
        if not line.strip():
            continue
        try:
            day, amount = line.split()
            parts.append((date.fromisoformat(day), Decimal(amount)))
        except (ValueError, InvalidOperation) as error:
            raise ActionRefused(_BAD_PARTS) from error
    if not parts:
        raise ActionRefused(_BAD_PARTS)
    return tuple(parts)


def _agree(ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]) -> None:
    port = chasing.partner(chasing.ARRANGEMENTS_POINT)
    case = ctx.db.scalar(
        select(ChasingCase).where(
            ChasingCase.tenant_id == ctx.tenant_id,
            ChasingCase.id == UUID(str(record_id)),
        )
    )
    if port is None or case is None or case.closed_on is not None:
        raise ActionRefused(_NOT_MADE)
    parts = parse_parts(str(values.get("parts") or ""))
    named = str(values.get("invoices") or "").replace(",", " ").split()
    found = chasing.debts_of(ctx.db, ctx.tenant_id, case.account_id, ctx.now)
    # only the invoices named; none named: all that are overdue today
    chosen = [d for d in found if (d.number in named if named else d.due_at < ctx.now)]
    if not chosen or (named and {d.number for d in chosen} != set(named)):
        raise ActionRefused(_NO_INVOICE)
    if port.agree(ctx, uuid4(), case.account_id, [d.invoice_id for d in chosen], parts):
        raise ActionRefused(_NOT_MADE)


def _cancel(ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]) -> None:
    port = chasing.partner(chasing.ARRANGEMENTS_POINT)
    row = ctx.db.scalar(
        select(PaymentArrangement).where(
            PaymentArrangement.tenant_id == ctx.tenant_id,
            PaymentArrangement.id == UUID(str(record_id)),
        )
    )
    if port is None or row is None or row.lifecycle != "accepted":
        raise ActionRefused(_ENDED)
    if port.end(ctx, row.id, row.subject_ref):
        raise ActionRefused(_ENDED)
    person = UUID(ctx.actor_id)
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_party_id=person,
        actor_type="user",
        actor_id=ctx.actor_id,
        action=CANCELLED_EVENT,
        entity_type="payment_arrangement",
        entity_id=str(record_id),
        details={"reason": str(values.get("why") or "")},
    )


def _offered(ctx: ListContext) -> bool:
    port = chasing.partner(chasing.ARRANGEMENTS_POINT)
    return port is not None and port.offered(ctx.db, ctx.tenant_id)


AGREE_ACTION = action(
    "arrange",
    LocalizedText("collections.arrangement.arrange", "Make an arrangement"),
    AGREE,
    _agree,
    ask=(
        ActionField(
            "parts",
            LocalizedText(
                "collections.arrangement.parts",
                "Parts, one on each line: date and amount",
            ),
            kind="textarea",
            required=True,
        ),
        ActionField(
            "invoices",
            LocalizedText(
                "collections.arrangement.invoices",
                "Invoice numbers (empty: all that are overdue)",
            ),
        ),
    ),
    refusals=(_NOT_MADE, _BAD_PARTS, _NO_INVOICE),
    when=_offered,
)

ARRANGEMENTS = resource(
    PaymentArrangement,
    lines=(resource(PaymentArrangementInstallment),),
    changes=False,
    actions=(
        action(
            "cancel",
            LocalizedText("collections.arrangement.cancel", "Cancel arrangement"),
            CANCEL,
            _cancel,
            ask=(
                ActionField(
                    "why",
                    LocalizedText("collections.arrangement.why", "Why"),
                    kind="textarea",
                    required=True,
                ),
            ),
            refusals=(_ENDED,),
            tone="negative",
            confirm=LocalizedText(
                "collections.arrangement.cancel_confirm",
                "Reminders, warning and stop go on for its invoices.",
            ),
        ),
    ),
)

__all__ = [
    "AGREE",
    "AGREE_ACTION",
    "ARRANGEMENTS",
    "CANCEL",
    "CANCELLED_EVENT",
    "parse_parts",
]
