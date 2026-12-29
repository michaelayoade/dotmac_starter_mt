"""Tenant-scoped persistence for the reusable projects aggregate."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import cast
from uuid import UUID

from dotmac_kernel import table_words
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Party, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import moves, says
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

SCHEMA = module_schema("projects")


class Project(Base, TimestampMixin):
    __tablename__ = "projects"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_projects_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_projects_tenant_code"),
        Index("ix_projects_tenant_status", "tenant_id", "status"),
        UniqueConstraint(
            "tenant_id", "order_line_id", name="uq_projects_tenant_order_line"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False)
    starts_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    due_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_by_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    #: The person who leads it (a party).
    owner_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: The template it was made from.
    template_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    project_type_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: Who it is done for (a party).
    customer_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: The customer sees its stages and days in their portal, under this name.
    customer_sees: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    customer_name: Mapped[str | None] = mapped_column(String(200))
    #: Records of modules that may be absent, each with the name it had.
    ticket_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    ticket_name: Mapped[str | None] = mapped_column(String(240), nullable=True)
    order_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    order_name: Mapped[str | None] = mapped_column(String(240), nullable=True)
    #: The sold order line it was made for.
    order_line_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: Set when that order was cancelled: a person decides what happens here.
    order_cancelled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    quote_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    quote_name: Mapped[str | None] = mapped_column(String(240), nullable=True)
    budget_amount: Mapped[Decimal | None] = mapped_column(Numeric(20, 6))
    budget_currency: Mapped[str | None] = mapped_column(String(3))
    #: The person the project is about (a party), where it is about one.
    about_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: The contractor who delivers it (a party: a firm or one person).
    contractor_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: What they are asked to do, in words written for them.
    contractor_brief: Mapped[str | None] = mapped_column(Text, nullable=True)


class ProjectTemplate(Base, TimestampMixin):
    __tablename__ = "project_templates"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_project_templates_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_project_templates_tenant_code"),
        UniqueConstraint(
            "tenant_id", "sold_ref", name="uq_project_templates_tenant_sold_ref"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    #: Who leads a project made from it, when none is said.
    owner_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    project_type_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: The sold item (a line's catalogue reference) that starts one by itself.
    sold_ref: Mapped[str | None] = mapped_column(String(240), nullable=True)


class ProjectTemplateTask(Base, TimestampMixin):
    __tablename__ = "project_template_tasks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "template_id"],
            [
                f"{SCHEMA}.project_templates.tenant_id",
                f"{SCHEMA}.project_templates.id",
            ],
            name="fk_project_template_tasks_template",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "tenant_id", "id", name="uq_project_template_tasks_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "template_id",
            "id",
            name="uq_project_template_tasks_template_id_id",
        ),
        UniqueConstraint(
            "tenant_id",
            "template_id",
            "key",
            name="uq_project_template_tasks_key",
        ),
        Index(
            "ix_project_template_tasks_order", "tenant_id", "template_id", "sort_order"
        ),
        CheckConstraint(
            "effort_hours >= 0", name="ck_project_template_tasks_effort_nonnegative"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    template_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: Who does the step, worked out when the list starts.
    doer: Mapped[str] = mapped_column(
        String(8), nullable=False, default="named", server_default="named"
    )
    doer_role: Mapped[str | None] = mapped_column(String(120), nullable=True)
    #: A document collected in this step; none when empty.
    document: Mapped[str | None] = mapped_column(String(200), nullable=True)
    document_optional: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    key: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    effort_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    #: Finishing the task made from this step starts the sold service.
    starts_service: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    #: A task made from this step asks for a visit.
    opens_visit: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: Who the task is given to when the project is made.
    assignee_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)


class ProjectTemplateTaskDependency(Base, TimestampMixin):
    __tablename__ = "project_template_task_dependencies"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "template_id", "template_task_id"],
            [
                f"{SCHEMA}.project_template_tasks.tenant_id",
                f"{SCHEMA}.project_template_tasks.template_id",
                f"{SCHEMA}.project_template_tasks.id",
            ],
            name="fk_template_dependencies_task",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "template_id", "depends_on_template_task_id"],
            [
                f"{SCHEMA}.project_template_tasks.tenant_id",
                f"{SCHEMA}.project_template_tasks.template_id",
                f"{SCHEMA}.project_template_tasks.id",
            ],
            name="fk_template_dependencies_predecessor",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "tenant_id",
            "template_id",
            "template_task_id",
            "depends_on_template_task_id",
            name="uq_template_task_dependencies_edge",
        ),
        CheckConstraint(
            "template_task_id <> depends_on_template_task_id",
            name="ck_template_task_dependencies_no_self",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    template_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    template_task_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    depends_on_template_task_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    dependency_type: Mapped[str] = mapped_column(String(24), nullable=False)
    lag_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class ProjectTask(Base, TimestampMixin):
    __tablename__ = "project_tasks"
    __table_args__ = (
        CheckConstraint(
            "percent_done BETWEEN 0 AND 100", name="ck_project_tasks_percent_done"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "project_id"],
            [f"{SCHEMA}.projects.tenant_id", f"{SCHEMA}.projects.id"],
            name="fk_project_tasks_project",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "project_id", "parent_task_id"],
            [
                f"{SCHEMA}.project_tasks.tenant_id",
                f"{SCHEMA}.project_tasks.project_id",
                f"{SCHEMA}.project_tasks.id",
            ],
            name="fk_project_tasks_parent",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "template_task_id"],
            [
                f"{SCHEMA}.project_template_tasks.tenant_id",
                f"{SCHEMA}.project_template_tasks.id",
            ],
            name="fk_project_tasks_template_task",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_project_tasks_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "project_id",
            "id",
            name="uq_project_tasks_project_id_id",
        ),
        UniqueConstraint(
            "tenant_id",
            "project_id",
            "template_task_id",
            name="uq_project_tasks_template_instance",
        ),
        Index("ix_project_tasks_status", "tenant_id", "project_id", "status"),
        CheckConstraint(
            "parent_task_id IS NULL OR parent_task_id <> id",
            name="ck_project_tasks_no_self_parent",
        ),
        CheckConstraint(
            "effort_hours >= 0", name="ck_project_tasks_effort_nonnegative"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    #: Empty: a task of its own, outside any project.
    project_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: The one person it is for; further helpers are `ProjectTaskAssignee`.
    assignee_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    parent_task_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    template_task_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: Copied from the template step when the list starts.
    document: Mapped[str | None] = mapped_column(String(200), nullable=True)
    document_optional: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    #: What it is about, where a module made it for a record: the record's kind
    #: and id, as notices name one. Never typed.
    about_kind: Mapped[str | None] = mapped_column(String(60), nullable=True)
    about_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: Why what was handed in came back.
    sent_back_because: Mapped[str | None] = mapped_column(String(400), nullable=True)
    #: Why it went to somebody other than the step asked for.
    given_because: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False)
    percent_done: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    effort_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    starts_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    due_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_by_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    #: Copied from the step: finishing it starts the sold service.
    starts_service: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )


class ProjectTaskDependency(Base, TimestampMixin):
    __tablename__ = "project_task_dependencies"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_project_task_dependencies_tenant_id_id"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "project_id", "task_id"],
            [
                f"{SCHEMA}.project_tasks.tenant_id",
                f"{SCHEMA}.project_tasks.project_id",
                f"{SCHEMA}.project_tasks.id",
            ],
            name="fk_task_dependencies_task",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "project_id", "depends_on_task_id"],
            [
                f"{SCHEMA}.project_tasks.tenant_id",
                f"{SCHEMA}.project_tasks.project_id",
                f"{SCHEMA}.project_tasks.id",
            ],
            name="fk_task_dependencies_predecessor",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "project_id",
            "task_id",
            "depends_on_task_id",
            name="uq_project_task_dependencies_edge",
        ),
        CheckConstraint(
            "task_id <> depends_on_task_id",
            name="ck_project_task_dependencies_no_self",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    #: Empty for a task of its own.
    project_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    task_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    depends_on_task_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    dependency_type: Mapped[str] = mapped_column(String(24), nullable=False)
    lag_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class ProjectTaskAssignee(Base, TimestampMixin):
    __tablename__ = "project_task_assignees"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "project_id", "task_id"],
            [
                f"{SCHEMA}.project_tasks.tenant_id",
                f"{SCHEMA}.project_tasks.project_id",
                f"{SCHEMA}.project_tasks.id",
            ],
            name="fk_project_task_assignees_task",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "tenant_id",
            "project_id",
            "task_id",
            "assignee_id",
            name="uq_project_task_assignees_member",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    #: Empty for a task of its own.
    project_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    task_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    assignee_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


# A body may be empty only after erasure, and "empty" means what Python's
# str.strip() removes.  btrim removes exactly those characters (`\v` is not
# written: PostgreSQL would read it as the letter v), so the database and the
# service agree.  PostgreSQL-only, so it is declared with ddl_if.
COMMENT_BODY_CHECK = (
    "withdrawn_at IS NOT NULL OR (body IS NOT NULL AND btrim(body, E' "
    "\\u0009\\u000a\\u000b\\u000c\\u000d\\u001c\\u001d\\u001e\\u001f\\u0085\\u00a0"
    "\\u1680\\u2000\\u2001\\u2002\\u2003\\u2004\\u2005\\u2006\\u2007\\u2008\\u2009"
    "\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000') <> '')"
)
COMMENT_WITHDRAWN_CHECK = (
    "(withdrawn_at IS NULL AND withdrawn_by_id IS NULL) OR "
    "(withdrawn_at IS NOT NULL AND withdrawn_by_id IS NOT NULL)"
)


class ProjectComment(Base, TimestampMixin):
    """One comment on a project, or on one of its tasks.

    The text is never edited.  A comment is withdrawn once (the line stays, the
    text is hidden) and a withdrawn comment may then have its text erased.  A
    database trigger enforces both, and ``app_user`` can neither delete a
    comment nor change its subject, author, date or internal flag.  Only the
    owning project or task being deleted removes a comment.

    ``project_id`` is always set, also for a task comment, so the task foreign
    key can never name a task of another project.  ``author_id`` is an opaque
    person id with no foreign key; empty means "not recorded".
    """

    __tablename__ = "project_comments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "project_id"],
            [f"{SCHEMA}.projects.tenant_id", f"{SCHEMA}.projects.id"],
            name="fk_project_comments_project",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "project_id", "task_id"],
            [
                f"{SCHEMA}.project_tasks.tenant_id",
                f"{SCHEMA}.project_tasks.project_id",
                f"{SCHEMA}.project_tasks.id",
            ],
            name="fk_project_comments_task",
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_project_comments_tenant_id_id"),
        CheckConstraint(COMMENT_WITHDRAWN_CHECK, name="ck_project_comments_withdrawn"),
        CheckConstraint(COMMENT_BODY_CHECK, name="ck_project_comments_body").ddl_if(
            dialect="postgresql"
        ),
        Index(
            "ix_project_comments_subject",
            "tenant_id",
            "project_id",
            "task_id",
            "created_at",
            "id",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    #: Empty for a task of its own.
    project_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    task_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    # No default: every caller must say whether the comment is internal.
    is_internal: Mapped[bool] = mapped_column(Boolean, nullable=False)
    author_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    withdrawn_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    withdrawn_by_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)


# A withdrawn one is shown without its words.
table_words.say(
    ProjectComment,
    read=("projects.project.read", "projects.task.read"),
    written_by=(
        "dotmac_projects.service:add_comment",
        "dotmac_projects.service:withdraw_comment",
    ),
    sees=table_words.STAFF,
)


class ProjectMember(Base, TimestampMixin):
    """A person of a project: they see its tasks."""

    __tablename__ = "project_members"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "project_id"],
            [f"{SCHEMA}.projects.tenant_id", f"{SCHEMA}.projects.id"],
            name="fk_project_members_project",
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_project_members_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "project_id", "person_id", name="uq_project_members_person"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    person_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    role: Mapped[str | None] = mapped_column(String(80), nullable=True)
    #: From this day they are no longer of the project; empty it to bring them back.
    left_on: Mapped[date | None] = mapped_column(Date(), nullable=True)


class ProjectBillingRate(Base, TimestampMixin):
    """The hourly rate agreed with the customer, from the day it holds. Hours
    are priced by the rate of the day they were worked."""

    __tablename__ = "project_billing_rates"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "project_id"],
            [f"{SCHEMA}.projects.tenant_id", f"{SCHEMA}.projects.id"],
            name="fk_project_billing_rates_project",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "tenant_id", "id", name="uq_project_billing_rates_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "project_id",
            "holds_from",
            name="uq_project_billing_rates_day",
        ),
        CheckConstraint("rate > 0", name="ck_project_billing_rates_rate"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    holds_from: Mapped[date] = mapped_column(Date(), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    rate: Mapped[Decimal] = mapped_column(Numeric(20, 6), nullable=False)


# Shown in the rate and billing actions' own forms.
table_words.say(
    ProjectBillingRate,
    read=("projects.project.change",),
    written_by=("projects.project.billing_rate",),
    sees=table_words.STAFF,
)


# The keys pj_0003 makes: a definition links only along a key the model shows.
for _model, _column, _target in (
    (Project, "owner_id", Party),
    (Project, "about_id", Party),
    (ProjectTemplate, "owner_id", Party),
    (ProjectTemplateTask, "assignee_id", Party),
    (ProjectTask, "assignee_id", Party),
    (ProjectMember, "person_id", Party),
    (Project, "customer_id", Party),
    (Project, "contractor_id", Party),
    (Project, "template_id", ProjectTemplate),
):
    _table = cast(Table, _model.__table__)
    _table.append_constraint(
        ForeignKeyConstraint(
            ["tenant_id", _column],
            [_target.__table__.c.tenant_id, _target.__table__.c.id],
            name="fk_project_members_person"
            if _column == "person_id"
            else f"fk_{_table.name}_{_column}",
        )
    )

# Recorded rows the database would remove with their parent: the ORM takes them.
Project.members = relationship(ProjectMember, cascade="all, delete-orphan")
Project.billing_rates = relationship(ProjectBillingRate, cascade="all, delete-orphan")
# A task may stand alone, so leaving a project is not a deletion.
Project.tasks = relationship(
    ProjectTask,
    foreign_keys=[ProjectTask.tenant_id, ProjectTask.project_id],
    cascade="all, delete",
)
ProjectTemplate.tasks = relationship(ProjectTemplateTask, cascade="all, delete-orphan")
# A task takes what it waits for with it, and the trail says so. Two keys lead
# from a dependency to a task, so the join is named.
ProjectTask.dependencies = relationship(
    ProjectTaskDependency,
    primaryjoin=(
        (ProjectTask.tenant_id == ProjectTaskDependency.tenant_id)
        & (ProjectTask.project_id == ProjectTaskDependency.project_id)
        & (ProjectTask.id == ProjectTaskDependency.task_id)
    ),
    foreign_keys=[
        ProjectTaskDependency.tenant_id,
        ProjectTaskDependency.project_id,
        ProjectTaskDependency.task_id,
    ],
    cascade="all, delete-orphan",
)


class ProjectShare(Base):
    """A project as another application may read it; ``id`` is the project's."""

    __tablename__ = "project_shares"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_project_shares_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    number: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    starts_on: Mapped[date | None] = mapped_column(Date)
    due_on: Mapped[date | None] = mapped_column(Date)
    completed_on: Mapped[date | None] = mapped_column(Date)
    #: Set while the project is removed: the other application is told it is gone.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Stamped by the database, for the list another application reads.
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


TENANT_MODELS = (
    ProjectShare,
    Project,
    ProjectTemplate,
    ProjectTemplateTask,
    ProjectTemplateTaskDependency,
    ProjectTask,
    ProjectTaskDependency,
    ProjectTaskAssignee,
    ProjectComment,
    ProjectMember,
    ProjectBillingRate,
)
#: Record kinds, declared in ``definitions.py``.
RECORD_TABLES = (
    "project_types",
    "project_milestones",
    "project_time_entries",
    "project_offers",
    "project_job_papers",
)
TENANT_TABLES = (*(model.__tablename__ for model in TENANT_MODELS), *RECORD_TABLES)

__all__ = [
    "COMMENT_BODY_CHECK",
    "COMMENT_WITHDRAWN_CHECK",
    "RECORD_TABLES",
    "SCHEMA",
    "TENANT_MODELS",
    "TENANT_TABLES",
    "Project",
    "ProjectBillingRate",
    "ProjectComment",
    "ProjectMember",
    "ProjectShare",
    "ProjectTask",
    "ProjectTaskAssignee",
    "ProjectTaskDependency",
    "ProjectTemplate",
    "ProjectTemplateTask",
    "ProjectTemplateTaskDependency",
]


# what a merge and a retiring do with each column that may name a person
says(ProjectMember.person_id, moves("place on a project", "false", keeps_one=True))
says(
    ProjectTaskAssignee.assignee_id,
    moves("task they help with", "false", keeps_one=True),
)
says(
    ProjectTask.about_id, moves("task about them", "status NOT IN ('done', 'canceled')")
)
says(
    ProjectTask.assignee_id,
    moves(
        "task given to them",
        "status NOT IN ('done', 'canceled')",
        in_merge="status NOT IN ('done', 'canceled')",
    ),
)
says(ProjectTemplateTask.assignee_id, moves("template task given to them", "false"))
says(ProjectTemplate.owner_id, moves("project template they lead", "false"))
says(
    Project.about_id,
    moves("project about them", "status NOT IN ('completed', 'canceled')"),
)
says(Project.customer_id, moves("project", "status NOT IN ('completed', 'canceled')"))
says(
    Project.contractor_id,
    moves("project they deliver", "status NOT IN ('completed', 'canceled')"),
)
says(
    Project.owner_id,
    moves(
        "project they lead",
        "status NOT IN ('completed', 'canceled')",
        in_merge="status NOT IN ('completed', 'canceled')",
    ),
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        Project,
        "created_by_id",
        reference(
            "Made by",
            why=(
                "Who made the project, as the step or command that made it named "
                "them; no rule reads it. No database key."
            ),
        ),
    ),
    (
        ProjectTask,
        "created_by_id",
        reference(
            "Made by",
            why=(
                "Who made the task, as the step, module or command that made it named"
                " them; no rule reads it. No database key."
            ),
        ),
    ),
    (
        ProjectTask,
        "about_id",
        reference(
            "About",
            why=(
                "The record the task was made for, of the kind beside it, named by "
                "the module that made it; that module finds its tasks by it. A person"
                " named here is moved when two people are put together. No database "
                "key."
            ),
        ),
    ),
    (
        ProjectComment,
        "author_id",
        reference(
            "Written by",
            why=(
                "Who wrote it, as the command that added it named them; the module "
                "does not check it and it is shown as the writer. No database key."
            ),
        ),
    ),
    (
        ProjectComment,
        "withdrawn_by_id",
        reference(
            "Withdrawn by",
            why=(
                "Who withdrew it, as the command that withdrew it named them; the "
                "module does not check it and no rule reads it. No database key."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
