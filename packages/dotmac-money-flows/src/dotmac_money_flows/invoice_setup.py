"""The charges that wait because something needed for their invoice is
missing."""

from __future__ import annotations

import enum
from datetime import datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    Use,
    action,
    amount,
    choice,
    currency,
    kept,
    kind,
    lets_go,
    moment,
    reference,
    steps,
    text,
)
from dotmac_kernel.lists import ListContext, Worked
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_money_flows.models import SCHEMA

WAITING_READ: Final = "money_flows.waiting.read"
WAITING_RETRY: Final = "money_flows.waiting.retry"
WAITING_STOP: Final = "money_flows.waiting.stop"
RETRY_TASK: Final = "money_flows:retry_charge"
STEP_TASK: Final = "money_flows:waiting_step"


class WaitingStatus(str, enum.Enum):
    waiting = "waiting"
    charged = "charged"
    withdrawn = "withdrawn"
    never = "never"
    stopped = "stopped"


#: Held by nobody: no person takes these steps; the "waiting_step" task does.
WAITING_SYSTEM: Final = "money_flows.waiting.system"
_OPEN: Final = ("waiting", "never")


def _system(
    code: str,
    label: str,
    from_states: tuple[str, ...],
    to: str,
    undone_by: str = "",
) -> Any:
    return action(
        code,
        label,
        right=WAITING_SYSTEM,
        from_states=from_states,
        to=to,
        undone_by=undone_by,
    )


def _bill_it_shows(ctx: ListContext, record_id: str) -> Worked:
    from dotmac_money_flows.waiting import bill_it_shows  # it imports this

    return bill_it_shows(ctx, record_id)


class WaitingCharge(Record):
    """A charge with no invoice yet, and why."""

    __tablename__ = "waiting_charges"
    __kind__ = kind(
        "waiting_charge",
        "Charge waiting",
        plural="Charges waiting",
        no_own_fields="money on its way",
        read=WAITING_READ,
        change=WAITING_RETRY,
        lifecycle=steps(
            "status",
            start="waiting",
            actions=(
                action(
                    "try_again",
                    "Try again",
                    right=WAITING_RETRY,
                    # "never" too: what a later version can charge is not lost
                    from_states=("waiting", "never"),
                    undone_by=(
                        "can't be undone, because it only asks for the charge "
                        "to be tried now"
                    ),
                ),
                # held after a restore only, and shut: ``waiting.BILL_AGAIN_READY``
                action(
                    "bill_it",
                    "Bill it",
                    right=WAITING_RETRY,
                    from_states=("waiting",),
                    bulk=True,
                    warns="The customer may already have an invoice for this from "
                    "before the restore. It also needs the right to issue invoices.",
                    works_out=lambda ctx, record_id, values: _bill_it_shows(
                        ctx, record_id
                    ),
                    undone_by=(
                        "can't be undone, because the invoice it leads to is "
                        "credited, not taken back"
                    ),
                ),
                lets_go(
                    action(
                        "stop",
                        "Stop",
                        right=WAITING_STOP,
                        from_states=("waiting", "never"),
                        to="stopped",
                        reason=True,
                        undone_by=(
                            "can't be undone, because a charge a person stopped "
                            "stays stopped"
                        ),
                    )
                ),
                # what nobody presses: a task takes these; every row is born waiting
                _system("charged", "Invoiced", _OPEN, "charged", "wait_again"),
                _system(
                    "withdraw", "No longer asked", _OPEN, "withdrawn", "wait_again"
                ),
                _system(
                    "lapse",
                    "Can't be charged",
                    ("waiting", "charged", "withdrawn"),
                    "never",
                    "wait_again",
                ),
                _system(
                    "wait_again",
                    "Waiting again",
                    ("never", "charged", "withdrawn"),
                    "waiting",
                    undone_by=(
                        "can't be undone, because the system records it from "
                        "what happened to the charge"
                    ),
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="reason",
        ends=kept("What was asked to be charged."),
    )
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id",
            "source_system",
            "source_kind",
            "source_fact_id",
            "source_fact_version",
            name="uq_waiting_charges_source",
        ),
        {"schema": SCHEMA},
    )

    status: Mapped[WaitingStatus] = choice(
        "Status", WaitingStatus, uses=Use.LIST | Use.PAGE | Use.FILTER
    )
    reason: Mapped[str] = text("Why it waits", 400, uses=Use.LIST | Use.PAGE | Use.SORT)
    since: Mapped[datetime] = moment("Waiting since", uses=Use.LIST | Use.PAGE)
    #: Paid and only the invoice missing: the money held for it.
    held: Mapped[Decimal | None] = amount(
        "Paid, invoice waiting", currency="held_currency", uses=Use.LIST | Use.PAGE
    )
    held_currency: Mapped[str | None] = currency("Currency", uses=Use.LIST | Use.PAGE)
    tried_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    #: The restore it waits because of, and the one a person said "Bill it" for:
    #: each the pause's mark.
    asked_restore: Mapped[str | None] = mapped_column(sa.String(64))
    answered_restore: Mapped[str | None] = mapped_column(sa.String(64))
    #: Never empty (``waiting.keep`` gives it): a link's column may be.
    billing_account_id: Mapped[UUID | None] = reference(
        "Customer account",
        why="billing keeps the account",
        of="billing.billing_account",
        uses=Use.LIST | Use.PAGE | Use.FILTER,
    )
    source_system: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    source_kind: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    source_fact_id: Mapped[str] = mapped_column(sa.String(160), nullable=False)
    source_fact_version: Mapped[str] = mapped_column(sa.String(80), nullable=False)


# billing's hold, shown: the charge it is held for is named by the source fact
WaitingCharge.__table__.c.held.info["copy_of"] = "source_fact_id"


TENANT_MODELS: Final = (WaitingCharge,)

__all__ = [
    "RETRY_TASK",
    "WaitingCharge",
    "WaitingStatus",
]
