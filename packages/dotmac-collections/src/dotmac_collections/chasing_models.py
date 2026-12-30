"""What chasing keeps: one open case for each account that owes something
overdue, and the disputes on its invoices. Organisations only. No amount is kept
here; what is owed is read from its owner each time."""

from __future__ import annotations

import enum
from collections.abc import Mapping
from datetime import date, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    action,
    choice,
    day,
    existing,
    kept,
    kind,
    lets_go,
    moment,
    reference,
    steps,
    text,
)
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import schema_table_args
from dotmac_kernel.party_held import ignored, says
from sqlalchemy import JSON, Date, DateTime, ForeignKey, Index, String, Text, Uuid
from sqlalchemy import text as sql
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_collections.models import SCHEMA

_SHOWN = Use.LIST | Use.PAGE | Use.FILE


class ArrangementState(enum.StrEnum):
    PROPOSED = "proposed"
    ACCEPTED = "accepted"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    #: Not kept: a part was missed, or a payment of it bounced.
    DEFAULTED = "defaulted"


class Handling(enum.StrEnum):
    CHASING = "chasing"
    PAUSED = "paused"


class ReachedStep(enum.StrEnum):
    NONE = "none"
    DUE_SOON = "due_soon"
    DUE_TODAY = "due_today"
    OVERDUE = "overdue"
    WARNING = "warning"
    STOPPED = "stopped"


class PersonNeeded(enum.StrEnum):
    """Why nothing more happens by itself and somebody has to look."""

    NO_DAYS_OF_GRACE = "no_days_of_grace"
    NEVER_STOPPED_BY_ITSELF = "never_by_itself"
    NOT_REACHED = "not_reached"
    #: A transfer slip nobody has looked at for the days a stop waits for it.
    SLIP_WAITS = "slip_waits"
    #: Money on the account covers the invoice: it is put there, not stopped.
    MONEY_ON_ACCOUNT = "money_on_account"


class DisputeStatus(enum.StrEnum):
    OPEN = "open"
    UPHELD = "upheld"
    REJECTED = "rejected"


class ChasingCase(Base, TimestampMixin):
    """Made and closed by the scheduled job; nobody adds one by hand."""

    __tablename__ = "chasing_cases"
    __table_args__ = (
        Index("uq_chasing_cases_tenant_id_id", "tenant_id", "id", unique=True),
        Index(
            "uq_chasing_cases_open",
            "tenant_id",
            "account_id",
            unique=True,
            postgresql_where=sql("closed_on IS NULL"),
            sqlite_where=sql("closed_on IS NULL"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    account_label: Mapped[str] = mapped_column(String(255), nullable=False)
    #: The name collection holds and access events use for the account.
    subject_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    opened_on: Mapped[date] = mapped_column(Date, nullable=False)
    closed_on: Mapped[date | None] = mapped_column(Date)
    oldest_due: Mapped[date] = mapped_column(Date, nullable=False)
    step: Mapped[ReachedStep] = mapped_column(String(16), nullable=False)
    handling: Mapped[Handling] = mapped_column(
        String(16), nullable=False, default=Handling.CHASING
    )
    #: Set while this case asks for the service to be stopped.
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The invoices the standing stop was made for.
    stopped_for: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    #: Invoice ref -> the day its warning was made.
    warned: Mapped[Mapping[str, Any]] = mapped_column(JSON, nullable=False)
    #: Invoice ref -> the first day its stop waited for a payment under way.
    waited: Mapped[Mapping[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    needs_person: Mapped[PersonNeeded | None] = mapped_column(String(24))
    #: Since when nothing has kept the case from being stopped; empty: something
    #: does. A warning handed over earlier no longer counts.
    free_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The last run that looked.
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Invoice ref -> {"failed": warnings that never arrived, "held": the first day
    #: its warning was held back for a payment under way}.
    tries: Mapped[Mapping[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    #: A payment of an arrangement bounced and nobody has said what happened.
    arrangement_broken: Mapped[str | None] = mapped_column(String(3))
    arrangement_note: Mapped[str | None] = mapped_column(Text)


existing(
    ChasingCase,
    kind(
        "chasing_case",
        "Chasing case",
        no_own_fields="what is owed",
        read="collections.chasing_case.read",
        change="collections.chasing_case.change",
        title="account_label",
        sees=EVERYONE_WITH_THE_RIGHT,
        no_import="Cases follow from what is owed.",
        lifecycle=steps(
            "handling",
            start="chasing",
            actions=(
                lets_go(
                    action(
                        "pause",
                        "Pause chasing",
                        right="collections.chasing_case.pause",
                        from_states=("chasing",),
                        to="paused",
                        reason=True,
                        warns="No more messages and no new stop. A stop already "
                        "made stays.",
                        bulk=True,
                        undone_by="resume",
                    )
                ),
                action(
                    "resume",
                    "Resume chasing",
                    right="collections.chasing_case.pause",
                    from_states=("paused",),
                    to="chasing",
                    bulk=True,
                    undone_by="pause",
                ),
                action(
                    "check_arrangement",
                    "Record a bounced arrangement payment",
                    right="collections.chasing_case.check_arrangement",
                    from_states=("chasing", "paused"),
                    sets=("arrangement_note",),
                    warns="Afterwards the arranged invoices can lead to a stop.",
                    undone_by=(
                        "can't be undone, because it records that the bounced "
                        "payment was looked at"
                    ),
                ),
            ),
        ),
        ends=kept("The record of what was chased and when."),
    ),
    account_label=text("Account", 255, uses=_SHOWN | Use.SEARCH),
    opened_on=day("Opened", uses=_SHOWN | Use.SORT),
    closed_on=day("Closed", uses=_SHOWN | Use.FILTER),
    oldest_due=day("Oldest due", uses=_SHOWN | Use.SORT | Use.FILTER),
    step=choice("Step", ReachedStep, uses=_SHOWN | Use.FILTER),
    handling=choice("Handling", Handling, uses=_SHOWN | Use.FILTER),
    stopped_at=moment("Stop asked", uses=_SHOWN),
    arrangement_broken=text("Arrangement payment bounced", 3, uses=_SHOWN | Use.FILTER),
    arrangement_note=text("What happened", uses=Use.PAGE),
    needs_person=choice("For a person", PersonNeeded, uses=_SHOWN | Use.FILTER),
)


class InvoiceDispute(Record):
    """A customer says an invoice is wrong. Chasing leaves that invoice alone
    until a person resolves it."""

    __tablename__ = "invoice_disputes"
    __kind__ = kind(
        "invoice_dispute",
        "Invoice dispute",
        no_own_fields="what is owed",
        read="collections.dispute.read",
        change="collections.dispute.change",
        title="invoice_number",
        sees=EVERYONE_WITH_THE_RIGHT,
        no_import="A dispute is raised on one invoice.",
        lifecycle=steps(
            "status",
            start="open",
            actions=(
                lets_go(
                    action(
                        "uphold",
                        "Resolve for the customer",
                        right="collections.dispute.resolve",
                        from_states=("open",),
                        to="upheld",
                        reason=True,
                        warns="Credit the invoice first: what stays open is chased "
                        "again.",
                        decides=True,
                        undone_by=(
                            "can't be undone, because the dispute is closed: "
                            "raise a new one"
                        ),
                    )
                ),
                action(
                    "reject",
                    "Resolve against the customer",
                    right="collections.dispute.resolve",
                    from_states=("open",),
                    to="rejected",
                    reason=True,
                    decides=True,
                    undone_by=(
                        "can't be undone, because the dispute is closed: "
                        "raise a new one"
                    ),
                ),
            ),
        ),
        ends=kept("A dispute is upheld or rejected; it stays."),
    )
    __table_args__ = (
        Index(
            "uq_invoice_disputes_open",
            "tenant_id",
            "invoice_id",
            unique=True,
            postgresql_where=sql("status = 'open'"),
            sqlite_where=sql("status = 'open'"),
        ),
        {"schema": SCHEMA},
    )

    invoice_number: Mapped[str | None] = text("Number", 255, uses=_SHOWN | Use.SEARCH)
    invoice_id: Mapped[UUID | None] = reference(
        "Invoice",
        why="Billing keeps the invoice; collections runs without it.",
        of="billing.billing_invoice",
        kept="invoice_number",
        uses=Use.PAGE | Use.CREATE,
    )
    account_id: Mapped[UUID | None] = reference(
        "Account", why="Taken from the invoice when the dispute is raised."
    )
    grounds: Mapped[str] = text("What is disputed", uses=Use.PAGE | Use.CREATE)
    status: Mapped[DisputeStatus] = choice(
        "State", DisputeStatus, default=DisputeStatus.OPEN, uses=_SHOWN | Use.FILTER
    )


class ReminderDay(Base, TimestampMixin):
    """What a customer was told about what they owe on a day. One reminder a
    customer a day, held by the database, whichever road told it; a stop notice
    is one an account a day and is never held back."""

    __tablename__ = "reminder_days"
    __table_args__ = (
        Index(
            "uq_reminder_days_reminder",
            "tenant_id",
            "customer_ref",
            "told_on",
            unique=True,
            postgresql_where=sql("kind = 'reminder'"),
            sqlite_where=sql("kind = 'reminder'"),
        ),
        Index(
            "uq_reminder_days_stop",
            "tenant_id",
            "account_ref",
            "told_on",
            unique=True,
            postgresql_where=sql("kind = 'stop'"),
            sqlite_where=sql("kind = 'stop'"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    #: The customer, or the account where no customer is named.
    customer_ref: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    account_ref: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    told_on: Mapped[date] = mapped_column(Date, nullable=False)
    #: What the message names: ``{"id": invoice, "warned": bool}``.
    invoices: Mapped[list[Any]] = mapped_column(JSON, nullable=False)


CHASING_TABLES: tuple[str, ...] = (
    "chasing_cases",
    "invoice_disputes",
    "reminder_days",
)

__all__ = [
    "CHASING_TABLES",
    "ChasingCase",
    "DisputeStatus",
    "Handling",
    "InvoiceDispute",
    "PersonNeeded",
    "ReachedStep",
]


# what a merge and a retiring do with each column that may name a person
says(ChasingCase.needs_person, ignored("words, not a person"))
says(
    ChasingCase.subject_ref, ignored("a customer account, which a merge never changes")
)
says(ReminderDay.customer_ref, ignored("history, kept in the name it was made in"))


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        ChasingCase,
        "account_id",
        reference(
            "Account",
            why=(
                "The billing account chased, of the billing module; no database " "key."
            ),
        ),
    ),
    (
        ReminderDay,
        "customer_ref",
        reference(
            "Customer",
            why=(
                "The customer told, or the account where no customer is named; the "
                "next reminder waits on this, and it keeps the name it was made in."
            ),
        ),
    ),
    (
        ReminderDay,
        "account_ref",
        reference(
            "Account",
            why=(
                "The billing account told about; a stop warning is checked by this "
                "just before it is sent."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
