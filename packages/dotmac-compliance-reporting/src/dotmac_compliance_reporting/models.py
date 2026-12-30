"""Tenant duties, their periods and what was sent for them."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from dotmac_kernel import table_words
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    Use,
    day,
    flag,
    kept,
    kind,
    moment,
    none,
    reference,
    whole,
)
from dotmac_kernel.doctype import reference as unguarded
from dotmac_kernel.doctype import (
    text as text_field,
)
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import ignored, moves, says
from sqlalchemy import (
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = module_schema("compliance")
_SHOWN = Use.LIST | Use.PAGE | Use.FILE


def tenant_id_column() -> Mapped[UUID]:
    return mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class ReportingObligation(Base, TimestampMixin):
    __tablename__ = "reporting_obligations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_reporting_obligations_tenant_id_id"
        ),
        UniqueConstraint("tenant_id", "code", name="uq_reporting_obligations_code"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    code: Mapped[str] = mapped_column(String(120), nullable=False)
    jurisdiction: Mapped[str] = mapped_column(String(120), nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    active: Mapped[bool] = mapped_column(nullable=False, default=True)
    #: The calendar. All empty: a duty without one.
    rhythm: Mapped[str | None] = mapped_column(String(10))
    starts_on: Mapped[date | None] = mapped_column(Date)
    responsible_party_id: Mapped[UUID | None] = unguarded(
        "Responsible party", why="a person, kept as it was"
    )
    #: A role that holds it instead of one person.
    responsible_role: Mapped[str | None] = mapped_column(String(80))
    #: The event a duty of the rhythm ``event`` is counted from.
    event_word: Mapped[str | None] = mapped_column(String(60))
    #: A period is done only with the filing's reference and its proof as a file.
    proof_needed: Mapped[bool] = mapped_column(
        nullable=False, default=False, server_default="false"
    )
    #: The proof that ticks its periods by itself; empty: a person does.
    proof_code: Mapped[str | None] = mapped_column(String(60))
    #: The file the duty makes itself when a period has ended: which layout of
    #: which data, as whom, and for periods ending from which day. All empty:
    #: a person adds the file.
    file_layout: Mapped[str | None] = mapped_column(String(120))
    file_data: Mapped[str | None] = mapped_column(String(120))
    file_by: Mapped[UUID | None] = unguarded("Made as", why="a person, kept as it was")
    file_since: Mapped[date | None] = mapped_column(Date)
    #: The one outside address it goes to, and whether it goes without a look.
    send_to: Mapped[str | None] = mapped_column(String(320))
    #: Days after a period ends before its file is made.
    file_days: Mapped[int | None] = mapped_column(Integer)
    send_by_itself: Mapped[bool] = mapped_column(nullable=False, default=False)
    #: Only a period ending on or after both of these goes by itself: the day the
    #: switch went on, and the day the job first ran for the duty.
    send_since: Mapped[date | None] = mapped_column(Date)
    file_job_since: Mapped[date | None] = mapped_column(Date)
    #: Why its file was last not made; empty once one is.
    file_not_made: Mapped[str | None] = mapped_column(String(300))


def _duty_key() -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["tenant_id", "obligation_id"],
        [
            f"{SCHEMA}.reporting_obligations.tenant_id",
            f"{SCHEMA}.reporting_obligations.id",
        ],
        ondelete="RESTRICT",
    )


class DutyTerm(Base):
    """When a duty is due, and at what rate, for periods from a day on."""

    __tablename__ = "duty_terms"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_duty_terms_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "obligation_id", "applies_from", name="uq_duty_terms_from"
        ),
        _duty_key(),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    obligation_id: Mapped[UUID] = unguarded(
        "Obligation",
        why="guarded by the database key to reporting_obligations, "
        "which is no record kind",
    )
    applies_from: Mapped[date] = mapped_column(Date, nullable=False)
    #: Day ``due_day`` of the month ``months_after`` after the period's last.
    due_day: Mapped[int | None] = mapped_column(Integer)
    months_after: Mapped[int | None] = mapped_column(Integer)
    #: Or, for an event: so many days after it.
    event_days: Mapped[int | None] = mapped_column(Integer)
    working_days: Mapped[bool] = mapped_column(nullable=False, default=False)
    #: A date on a day off: ``unchanged``, ``before`` or ``after``.
    day_off: Mapped[str] = mapped_column(String(10), nullable=False, default="before")
    #: A percentage in hundredths of one per cent; empty where none applies.
    rate_basis_points: Mapped[int | None] = mapped_column(Integer)


class DutyPeriod(Base, TimestampMixin):
    """One period of a duty. Soon and late follow from ``due_on``."""

    __tablename__ = "duty_periods"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_duty_periods_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "obligation_id",
            "period_start",
            "subject",
            name="uq_duty_periods_one",
        ),
        _duty_key(),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    obligation_id: Mapped[UUID] = unguarded(
        "Obligation",
        why="guarded by the database key to reporting_obligations, "
        "which is no record kind",
    )
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    due_on: Mapped[date] = mapped_column(Date, nullable=False)
    rate_basis_points: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="open")
    closed_by_id: Mapped[UUID | None] = unguarded(
        "Closed by", why="a person, kept as it was"
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The proof when done; the reason when it does not apply.
    proof: Mapped[str | None] = mapped_column(String(500))
    #: The proof that ticked it, so it opens again when that is undone.
    proof_source: Mapped[str | None] = mapped_column(String(60))
    #: What the event was about; empty for a period of the calendar.
    subject: Mapped[str] = mapped_column(String(80), nullable=False, default="")


class SentStatus(StrEnum):
    PREPARING = "preparing"
    LOOKED = "looked_at"
    #: A message holds it and has not gone yet.
    ON_ITS_WAY = "on_its_way"
    SENT = "sent"


class SentFile(Base, TimestampMixin):
    """One sending of a duty's period. The file is kept on its record."""

    __tablename__ = "sent_files"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sent_files_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "period_id", "number", name="uq_sent_files_number"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "period_id"],
            [f"{SCHEMA}.duty_periods.tenant_id", f"{SCHEMA}.duty_periods.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "replaces_id"],
            [f"{SCHEMA}.sent_files.tenant_id", f"{SCHEMA}.sent_files.id"],
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    period_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    replaces_id: Mapped[UUID | None] = mapped_column(Uuid())
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    made_by: Mapped[UUID] = unguarded("Made by", why="a person, kept as it was")
    looked_by: Mapped[UUID | None] = unguarded(
        "Looked at by", why="a person, kept as it was"
    )
    looked_by_name: Mapped[str | None] = mapped_column(String(200))
    looked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_by: Mapped[UUID | None] = unguarded("Sent by", why="a person, kept as it was")
    sent_by_name: Mapped[str | None] = mapped_column(String(200))
    sent_on: Mapped[date | None] = mapped_column(Date)
    sent_how: Mapped[str | None] = mapped_column(String(500))
    #: The message that carries it, while the duty sends it itself.
    dispatch_id: Mapped[UUID | None] = unguarded(
        "Message", why="a queued message of the kernel, kept as it was"
    )
    #: The duty sent it itself: nobody looked at it first.
    by_duty: Mapped[bool] = mapped_column(nullable=False, default=False)
    #: The rights of the data the file was made from, spaces between: who opens
    #: it holds them all. Empty: a person adds the file. NULL: not known.
    data_rights: Mapped[str | None] = mapped_column(Text)
    #: The ids of the files somebody looked at, spaces between.
    looked_files: Mapped[str | None] = mapped_column(Text)
    #: Why the duty did not send it by itself.
    held_why: Mapped[str | None] = mapped_column(String(300))


class FigureShared(Record):
    """One figure that may leave for another application: which one, and the
    person as whom it is read."""

    __tablename__ = "figures_shared"
    __kind__ = kind(
        "figure_shared",
        "Figure shared",
        read="compliance_reporting.figure_shared.read",
        change="compliance_reporting.figures.share",
        lifecycle=none("shared, or switched off"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="figure",
        ends=kept("what was shared, and by whom, is kept"),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "figure", name="uq_figures_shared_figure"),
        {"schema": SCHEMA},
    )

    figure: Mapped[str] = text_field("Figure", 120, uses=_SHOWN | Use.FORM)
    shared: Mapped[bool] = flag("Shared", True, uses=_SHOWN | Use.FORM)
    shared_by: Mapped[UUID | None] = unguarded(
        "Read as", why="a person, kept as it was"
    )


class FigureShare(Base):
    """One figure of one ended period, as another application reads it."""

    __tablename__ = "figure_shares"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_figure_shares_id"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = tenant_id_column()
    code: Mapped[str] = mapped_column(String(120), nullable=False)
    label: Mapped[str | None] = mapped_column(String(200))
    meaning: Mapped[str | None] = mapped_column(String(600))
    value: Mapped[str | None] = mapped_column(String(40))
    #: What was said before, once a said figure has changed.
    earlier: Mapped[str | None] = mapped_column(String(40))
    currency: Mapped[str | None] = mapped_column(String(3))
    first: Mapped[date] = mapped_column(Date, nullable=False)
    last: Mapped[date] = mapped_column(Date, nullable=False)
    left_out: Mapped[str | None] = mapped_column(String(300))
    #: The last value said and the one before it, kept while the figure has
    #: none or is taken back. Never published.
    said_value: Mapped[str | None] = mapped_column(String(40))
    said_currency: Mapped[str | None] = mapped_column(String(3))
    said_earlier: Mapped[str | None] = mapped_column(String(40))
    #: When the job last worked it out, and the day it then looked at the books.
    worked_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    books_seen_to: Mapped[date | None] = mapped_column(Date)
    #: Stamped by the database, for the list another application reads.
    version: Mapped[int] = mapped_column(nullable=False, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class OtherFigure(Record):
    """A figure of another application, as it last said. Read only."""

    __tablename__ = "other_figures"
    __kind__ = kind(
        "other_figure",
        "Figure of another application",
        read="compliance_reporting.other_figure.read",
        change="compliance_reporting.other_figure.change",
        lifecycle=none("as the other application last said it"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="label",
        ends=kept("what another application sent is kept"),
        no_import="only the other application adds these",
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "installation_id",
            "other_id",
            name="uq_other_figures_sender",
        ),
        {"schema": SCHEMA},
    )

    installation_id: Mapped[UUID] = mapped_column(Uuid())
    other_id: Mapped[str] = mapped_column(String(80))
    source: Mapped[str] = text_field("From", 80, uses=_SHOWN | Use.FILTER)
    code: Mapped[str] = text_field("Figure code", 120, uses=_SHOWN)
    label: Mapped[str | None] = text_field("Figure", 200, uses=_SHOWN)
    meaning: Mapped[str | None] = text_field("How it is counted", 600, uses=Use.PAGE)
    value: Mapped[str | None] = text_field("Value", 40, uses=_SHOWN)
    earlier: Mapped[str | None] = text_field("Said before", 40, uses=_SHOWN)
    currency: Mapped[str | None] = text_field("Currency", 3, uses=_SHOWN)
    first: Mapped[date] = day("From day", uses=_SHOWN)
    last: Mapped[date] = day("To day", uses=_SHOWN)
    left_out: Mapped[str | None] = text_field("Left out", 300, uses=_SHOWN)
    read_at: Mapped[datetime | None] = moment("Read at", uses=_SHOWN)
    #: As the other application says: when it last worked the figure out.
    worked_out_at: Mapped[datetime | None] = moment("Worked out at", uses=_SHOWN)
    books_seen_to: Mapped[date | None] = day("Books looked at until", uses=_SHOWN)
    #: Set while its connection is not current.
    last_known_on: Mapped[date | None] = day(
        "Last known (not current)", uses=Use.LIST | Use.FILTER
    )


class HeadcountStatement(Record):
    """The staff of one ended period, counted once. Confirming it is what lets
    the numbers into a file and to another application."""

    __tablename__ = "headcount_statements"
    __kind__ = kind(
        "headcount_statement",
        "Headcount statement",
        read="compliance_reporting.headcount.read",
        # counting; confirming is another right, on its own two actions
        change="compliance_reporting.headcount.count",
        lifecycle=none("counted, then confirmed or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="title",
        ends=kept("what was counted, and who confirmed it, is kept"),
        no_import="counted here, never taken from a file",
    )
    __table_args__ = ({"schema": SCHEMA},)

    title: Mapped[str] = text_field("Period", 40, uses=_SHOWN)
    first: Mapped[date] = day("From day", uses=_SHOWN | Use.CREATE)
    last: Mapped[date] = day("To day", uses=_SHOWN | Use.CREATE)
    numbers: Mapped[str] = text_field("Staff counted", uses=Use.PAGE)
    confirmed: Mapped[bool] = flag("Confirmed and shared", False, uses=_SHOWN)
    counted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    counted_by: Mapped[UUID | None] = unguarded(
        "Counted by", why="a person, kept as it was"
    )
    confirmed_by: Mapped[UUID | None] = unguarded(
        "Confirmed by", why="a person, kept as it was"
    )


class HeadcountCount(Base):
    """One group of a statement, as counted."""

    __tablename__ = "headcount_counts"
    __table_args__ = (schema_table_args(SCHEMA),)
    tenant_id: Mapped[UUID] = tenant_id_column()
    statement_id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    part: Mapped[str] = mapped_column(String(120), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, nullable=False)


class HeadcountShare(Base):
    """One confirmed group of one period, as another application reads it."""

    __tablename__ = "headcount_shares"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_headcount_shares_id"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = tenant_id_column()
    part: Mapped[str] = mapped_column(String(120), nullable=False)
    value: Mapped[str | None] = mapped_column(String(12))
    earlier: Mapped[str | None] = mapped_column(String(12))
    #: All groups of the period together: the receiver sees one is missing.
    total: Mapped[int | None] = mapped_column(Integer)
    first: Mapped[date] = mapped_column(Date, nullable=False)
    last: Mapped[date] = mapped_column(Date, nullable=False)
    left_out: Mapped[str | None] = mapped_column(String(300))
    #: Kept while taken back. Never published.
    said_value: Mapped[str | None] = mapped_column(String(12))
    said_earlier: Mapped[str | None] = mapped_column(String(12))
    version: Mapped[int] = mapped_column(nullable=False, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class RegulatorCategory(Record):
    """Under which of the regulator's categories our kind of complaint is filed,
    from a day. What a filed return used is never changed."""

    __tablename__ = "regulator_categories"
    __kind__ = kind(
        "regulator_category",
        "Regulator category",
        read="compliance_reporting.regulator_category.read",
        change="compliance_reporting.calendar.manage",
        lifecycle=none("in force from its day"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="ours",
        plural="Regulator categories",
        ends=kept("what a filed return was made with is kept"),
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "from_day", "ours", name="uq_regulator_categories_day"
        ),
        {"schema": SCHEMA},
    )

    from_day: Mapped[date] = day("From", uses=_SHOWN | Use.FORM | Use.FILTER)
    ours: Mapped[str] = text_field(
        "Our kind of complaint", 120, uses=_SHOWN | Use.FORM | Use.SEARCH
    )
    theirs: Mapped[str] = text_field(
        "The regulator's category", 200, uses=_SHOWN | Use.FORM
    )


class OtherHeadcount(Record):
    """A group of another application's staff numbers. Read only."""

    __tablename__ = "other_headcounts"
    __kind__ = kind(
        "other_headcount",
        "Staff numbers of another application",
        read="compliance_reporting.other_headcount.read",
        change="compliance_reporting.other_headcount.change",
        lifecycle=none("as the other application last said it"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="part",
        ends=kept("what another application sent is kept"),
        no_import="only the other application adds these",
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "installation_id",
            "other_id",
            name="uq_other_headcounts_sender",
        ),
        {"schema": SCHEMA},
    )

    installation_id: Mapped[UUID] = mapped_column(Uuid())
    other_id: Mapped[str] = mapped_column(String(80))
    source: Mapped[str] = text_field("From", 80, uses=_SHOWN | Use.FILTER)
    part: Mapped[str] = text_field("Group", 120, uses=_SHOWN)
    value: Mapped[int | None] = whole("Staff", uses=_SHOWN)
    earlier: Mapped[int | None] = whole("Said before", uses=_SHOWN)
    total: Mapped[int | None] = whole("All staff of the period", uses=Use.PAGE)
    first: Mapped[date] = day("From day", uses=_SHOWN)
    last: Mapped[date] = day("To day", uses=_SHOWN)
    left_out: Mapped[str | None] = text_field("Left out", 300, uses=_SHOWN)
    read_at: Mapped[datetime | None] = moment("Read at", uses=_SHOWN)
    last_known_on: Mapped[date | None] = day(
        "Last known (not current)", uses=Use.LIST | Use.FILTER
    )


TENANT_MODELS = (
    HeadcountStatement,
    HeadcountCount,
    HeadcountShare,
    OtherHeadcount,
    FigureShared,
    RegulatorCategory,
    FigureShare,
    OtherFigure,
    SentFile,
    ReportingObligation,
    DutyTerm,
    DutyPeriod,
)
TENANT_TABLES = tuple(model.__tablename__ for model in TENANT_MODELS)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        HeadcountCount,
        "statement_id",
        reference(
            "Statement",
            why="The headcount statement this group was counted for.",
        ),
    ),
    (
        OtherFigure,
        "installation_id",
        reference(
            "Connection",
            why="The connection the other application sends this figure by.",
        ),
    ),
    (
        OtherHeadcount,
        "installation_id",
        reference(
            "Connection",
            why="The connection the other application sends these staff numbers by.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "SCHEMA",
    "TENANT_MODELS",
    "TENANT_TABLES",
    "DutyPeriod",
    "DutyTerm",
    "FigureShare",
    "FigureShared",
    "HeadcountCount",
    "HeadcountShare",
    "HeadcountStatement",
    "OtherFigure",
    "OtherHeadcount",
    "RegulatorCategory",
    "ReportingObligation",
    "SentFile",
]


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

# its values show only as the due dates of the periods
table_words.say(
    DutyTerm,
    written_by=("compliance_reporting.duties.term",),
    shown=False,
)


# what a merge and a retiring do with each column that may name a person
says(DutyPeriod.subject, ignored("words, not a person"))
says(
    ReportingObligation.responsible_party_id,
    moves("duty they answer for", "active", in_merge="active"),
)
