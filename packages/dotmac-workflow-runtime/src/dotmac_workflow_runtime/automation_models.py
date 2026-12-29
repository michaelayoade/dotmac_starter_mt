"""A saved rule, and the record of each time it was due."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, uuid_pk
from dotmac_kernel.namespaces import schema_table_args
from dotmac_kernel.party_held import holds, says
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_workflow_runtime.models import SCHEMA, tenant_id_column

EVENTS = ("made", "changed", "status", "date", "schedule")
RUN_STATES = ("waiting", "done", "skipped", "failed")


@audited()
class AutomationRule(Base):
    __tablename__ = "automation_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_automation_rules_tenant_id_id"),
        CheckConstraint(
            "event IN ('made', 'changed', 'status', 'date', 'schedule')",
            name="ck_automation_rules_event",
        ),
        Index("ix_automation_rules_tenant_kind", "tenant_id", "record_kind"),
        # one rule per organisation and step of a ready-made set
        Index(
            "uq_automation_rules_step",
            "tenant_id",
            "set_code",
            "step_code",
            unique=True,
            postgresql_where=text("set_code <> ''"),
            sqlite_where=text("set_code <> ''"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    record_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    event: Mapped[str] = mapped_column(String(20), nullable=False)
    #: ``status``: the status reached. ``date``: the field. ``schedule``: the
    #: period (``hour``, ``day``, ``week``).
    event_value: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    #: ``date``: days after the date (before it when negative).
    offset_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    conditions: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    #: ``action:<code>`` of the record, or the code of an offered effect.
    effect: Mapped[str] = mapped_column(String(160), nullable=False)
    values: Mapped[dict[str, Any]] = mapped_column(
        "effect_values", JSON, nullable=False, default=dict
    )
    #: Who saved it last. It never does more than this person may.
    maker_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    stop_others: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: Why the program stopped it; empty while it runs.
    paused_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    #: The version in force; none while the rule is a draft.
    published_version: Mapped[int | None] = mapped_column(Integer)
    #: ``date`` and ``schedule``: the company's time of day, ``HH:MM``; empty:
    #: from midnight.
    at_time: Mapped[str] = mapped_column(String(5), nullable=False, default="")
    #: Done at most once for a record.
    once: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: The mark of a step of a ready-made set; empty for a hand-made rule. A
    #: marked rule runs as the set's service actor, which is its ``maker_id``.
    set_code: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    step_code: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    #: The delivered version of the step this rule was made from.
    step_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: The rights somebody who held them switched the step on with: a ceiling
    #: on what is derived from the delivered step, never a role.
    agreed_rights: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    #: Put away: it runs no more, its runs and versions stay, it can come back.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    archived_by: Mapped[UUID | None] = mapped_column(Uuid())


@audited(record=False)
class AutomationRuleVersion(Base):
    """What a rule said, who saved it and when, and who published it."""

    __tablename__ = "automation_rule_versions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_automation_rule_versions_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "rule_id",
            "version",
            name="uq_automation_rule_versions_number",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "rule_id"],
            [
                "mod_workflow.automation_rules.tenant_id",
                "mod_workflow.automation_rules.id",
            ],
            ondelete="CASCADE",
            name="fk_automation_rule_versions_rule",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    rule_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    definition: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    saved_by: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    saved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    published_by: Mapped[UUID | None] = mapped_column(Uuid())
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


@audited(record=False)
class AutomationRun(Base):
    __tablename__ = "automation_runs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_automation_runs_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "rule_id", "dedupe", name="uq_automation_runs_once"
        ),
        UniqueConstraint(
            "tenant_id", "rule_id", "once_key", name="uq_automation_runs_once_key"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "rule_id"],
            [
                "mod_workflow.automation_rules.tenant_id",
                "mod_workflow.automation_rules.id",
            ],
            ondelete="CASCADE",
            name="fk_automation_runs_rule",
        ),
        CheckConstraint(
            "status IN ('waiting', 'done', 'skipped', 'failed')",
            name="ck_automation_runs_status",
        ),
        Index("ix_automation_runs_waiting", "tenant_id", "status", "made_at"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    rule_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    rule_version: Mapped[int] = mapped_column(Integer, nullable=False)
    record_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: One event of one record; rules reacting to it share it.
    event_ref: Mapped[str] = mapped_column(String(80), nullable=False)
    dedupe: Mapped[str] = mapped_column(String(160), nullable=False)
    #: The rules that led here, first one first.
    chain: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="waiting")
    outcome: Mapped[str] = mapped_column(Text, nullable=False, default="")
    made_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Faults so far, and when it is tried again.
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    try_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Taken in the save that does it, for a rule that runs once per record.
    once_key: Mapped[str | None] = mapped_column(String(160))
    #: Who asked for a failed run to be tried again; empty for every other run.
    asked_by: Mapped[UUID | None] = mapped_column(Uuid())
    #: The values before the change, of the fields the rule asks about.
    before: Mapped[dict[str, str]] = mapped_column(
        "before_values", JSON, nullable=False, default=dict
    )


@audited()
class AutomationSetActor(Base):
    """Who a ready-made set runs as: not a person. No sign-in, no role, in no
    list of people; its ``id`` is the ``maker_id`` of the set's rules, and its
    rights are derived each time from the steps that are on."""

    __tablename__ = "automation_set_actors"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_automation_set_actors_tenant_id_id"
        ),
        UniqueConstraint("tenant_id", "set_code", name="uq_automation_set_actors_set"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    set_code: Mapped[str] = mapped_column(String(80), nullable=False)
    #: Who switched it on, or took it over.
    owner_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    since: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


AUTOMATION_TABLES = (
    AutomationRule.__tablename__,
    AutomationRun.__tablename__,
    AutomationRuleVersion.__tablename__,
    AutomationSetActor.__tablename__,
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        AutomationRuleVersion,
        "saved_by",
        reference(
            "Saved by",
            why=(
                "Who saved this version; the person who switched on a ready-made "
                "set for its rules."
            ),
        ),
    ),
    (
        AutomationRuleVersion,
        "published_by",
        reference(
            "Published by",
            why="Who published this version; empty before it is published.",
        ),
    ),
    (
        AutomationRule,
        "archived_by",
        reference(
            "Archived by",
            why="Who archived the rule; emptied when it is brought back.",
        ),
    ),
    (
        AutomationRun,
        "record_id",
        reference(
            "Record",
            why="The record the rule ran on.",
        ),
    ),
    (
        AutomationRun,
        "asked_by",
        reference(
            "Asked by",
            why="The person who asked for the run again; empty otherwise.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "AUTOMATION_TABLES",
    "EVENTS",
    "RUN_STATES",
    "AutomationRule",
    "AutomationRuleVersion",
    "AutomationRun",
    "AutomationSetActor",
]

# who these name when two are put together or one is retired (party_held)
# a rule does what its maker may do, so a merge never gives it another maker
says(AutomationRule.maker_id, holds("automation rule that runs as them", "enabled"))
says(AutomationSetActor.owner_id, holds("set of automation rules they answer for"))
