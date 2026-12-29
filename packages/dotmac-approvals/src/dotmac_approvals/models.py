"""Approval state on explicit tenant and platform planes (ADR-0023, ADR-0026 § 5).

The approval tables are declared per plane, separately rather than shared with a
nullable tenant column or a `platform` flag. Both plane tuples are populated
because both planes exist in production today: ERP approves back-office subjects
for a tenant, and the vendor control plane approves fleet-plan subjects with no
tenant at all.

Three rules hold across every table here, and each is a finding from the audit:

- **No foreign key crosses the planes**, and none points into an adopting
  product's domain schema. `subject_id` is an opaque string reference, not a
  relation — a module that could join to `finance.invoices` would be a second
  reader of another owner's tables and un-installable beside a product that
  spells them differently.
- **The policy revision is immutable.** `(policy_code, version)` is unique and
  never updated. ERP's mutable workflow row let an edit reinterpret requests
  already in flight; nothing here can be rewritten after publication, and a
  request records the exact version it was opened against.
- **A duplicate decision is impossible, not merely refused.** The unique
  constraint on `(request_id, level, actor_id)` is what makes quorum count
  distinct people under concurrency, where an in-memory check alone would not.

`levels` is `sa.JSON` rather than `JSONB` deliberately: the unit suite runs on
SQLite and the shape is read whole, never queried into. Postgres stores it as
`json`, and no index or predicate here depends on the difference.
"""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from dotmac_kernel import table_words
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import holds, ignored, says
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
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

SCHEMA = module_schema("approvals")

# `sha256:` + 64 hex. Sized once, used by every digest column on both planes.
_DIGEST_LENGTH = 71
# Long enough for a readable operator-chosen code, short enough to index. Matches
# the vendor control plane's own `String(120)`, which is the shape being ported.
_CODE_LENGTH = 120
# An opaque foreign identifier, printed as text. Vendor CP uses `String(200)`.
_SUBJECT_ID_LENGTH = 200


class _PolicyColumns:
    """Plane-independent policy revision, declared once for both tables."""

    policy_code: Mapped[str] = mapped_column(String(_CODE_LENGTH), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    levels: Mapped[list[dict[str, object]]] = mapped_column(JSON, nullable=False)
    allow_self_approval: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True
    )
    # The digest of the policy DOCUMENT — Vendor CP's "policy content hashes".
    # It is what lets a cutover prove an imported revision is byte-identical to
    # the one it replaced, rather than merely similarly named.
    document_digest: Mapped[str] = mapped_column(String(_DIGEST_LENGTH), nullable=False)


class _RequestColumns:
    """Plane-independent request, declared once for both tables."""

    policy_code: Mapped[str] = mapped_column(String(_CODE_LENGTH), nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    subject_type: Mapped[str] = mapped_column(String(_CODE_LENGTH), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(_SUBJECT_ID_LENGTH), nullable=False)
    content_digest: Mapped[str] = mapped_column(String(_DIGEST_LENGTH), nullable=False)
    requested_by: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    current_level: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # Command idempotency (Vendor CP delta). ERP had none on submit, so a retried
    # submission opened a second request against the same subject.
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


class _DecisionColumns:
    """Plane-independent decision, declared once for both tables."""

    level: Mapped[int] = mapped_column(Integer, nullable=False)
    actor_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Delegation survives as PROVENANCE on an approve, which is what ERP's rows
    # actually recorded — never as a separate action that changes state.
    delegated_from: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    mfa_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class _WithdrawalColumns:
    """One immutable withdrawal of a completed approval."""

    actor_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    authority_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    effective_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    external_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


# ── Tenant plane ────────────────────────────────────────────────────────────


class ApprovalPolicy(Base, _PolicyColumns, TimestampMixin):
    """An immutable tenant-scoped policy revision."""

    __tablename__ = "approval_policies"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_approval_policies_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "policy_code",
            "version",
            name="uq_approval_policies_tenant_code_version",
        ),
        Index("ix_approval_policies_tenant_code", "tenant_id", "policy_code"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class ApprovalRequest(Base, _RequestColumns, TimestampMixin):
    """One tenant-scoped request, bound to exact content and to EITHER a policy
    revision OR a published process definition, never both."""

    __tablename__ = "approval_requests"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_approval_requests_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "idempotency_key",
            name="uq_approval_requests_tenant_idempotency",
        ),
        Index(
            "ix_approval_requests_tenant_subject",
            "tenant_id",
            "subject_type",
            "subject_id",
        ),
        Index("ix_approval_requests_tenant_state", "tenant_id", "state"),
        CheckConstraint(
            "(policy_code IS NOT NULL AND policy_version IS NOT NULL "
            "AND definition_id IS NULL) OR (policy_code IS NULL "
            "AND policy_version IS NULL AND definition_id IS NOT NULL)",
            name="ck_approval_requests_one_basis",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "definition_id"],
            [
                f"{SCHEMA}.process_definitions.tenant_id",
                f"{SCHEMA}.process_definitions.id",
            ],
            name="fk_approval_requests_definition",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    policy_code: Mapped[str | None] = mapped_column(  # type: ignore[assignment]
        String(_CODE_LENGTH), nullable=True
    )
    policy_version: Mapped[int | None] = mapped_column(  # type: ignore[assignment]
        Integer, nullable=True
    )
    definition_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)


class ApprovalDecision(Base, _DecisionColumns, TimestampMixin):
    """One actor's decision on a tenant request. Append-only by contract."""

    __tablename__ = "approval_decisions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "request_id",
            "level",
            "actor_id",
            name="uq_approval_decisions_one_vote",
        ),
        Index("ix_approval_decisions_tenant_request", "tenant_id", "request_id"),
        # A vote belongs to its request's tenant (`ap_0006`).
        ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            [f"{SCHEMA}.approval_requests.tenant_id", f"{SCHEMA}.approval_requests.id"],
            name="fk_approval_decisions_request",
            ondelete="CASCADE",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    request_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: The voter was one of the item's own people.
    own_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class ApprovalDelegation(Base, TimestampMixin):
    """From whom, to whom, from date, to date. Checked at the vote."""

    __tablename__ = "approval_delegations"
    __table_args__ = (
        CheckConstraint("ends_on >= starts_on", name="ck_approval_delegations_dates"),
        CheckConstraint(
            "from_person <> to_person", name="ck_approval_delegations_two_people"
        ),
        Index("ix_approval_delegations_tenant_to", "tenant_id", "to_person"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    from_person: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    to_person: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    starts_on: Mapped[date] = mapped_column(Date, nullable=False)
    ends_on: Mapped[date] = mapped_column(Date, nullable=False)
    created_by: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ApprovalWithdrawal(Base, _WithdrawalColumns):
    """Tenant withdrawal evidence; one immutable row per approved request."""

    __tablename__ = "approval_withdrawals"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            [f"{SCHEMA}.approval_requests.tenant_id", f"{SCHEMA}.approval_requests.id"],
            name="fk_approval_withdrawals_request",
        ),
        UniqueConstraint(
            "tenant_id", "request_id", name="uq_approval_withdrawals_request"
        ),
        UniqueConstraint(
            "tenant_id", "external_ref", name="uq_approval_withdrawals_external_ref"
        ),
        CheckConstraint(
            "effective_at >= approved_at",
            name="ck_approval_withdrawals_effective_after_approval",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    request_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


class ProcessSetting(Base, TimestampMixin):
    """An organisation's settings for one declared process. No row: defaults."""

    __tablename__ = "process_settings"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "process_code", name="uq_process_settings_tenant_code"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    process_code: Mapped[str] = mapped_column(String(_CODE_LENGTH), nullable=False)
    approval_required: Mapped[bool] = mapped_column(Boolean, nullable=False)
    allow_own_approval: Mapped[bool] = mapped_column(Boolean, nullable=False)
    allow_repeat_approver: Mapped[bool] = mapped_column(Boolean, nullable=False)
    require_approver_limit: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    fallback_approver: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    above_approved: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="approve_again",
        server_default=text("'approve_again'"),
    )
    skip_within_approved: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    updated_by: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


class AuthorityLimit(Base, TimestampMixin):
    """What one person or role may approve of one process, over one period."""

    __tablename__ = "authority_limits"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "process_code",
            "holder_kind",
            "holder_ref",
            "period",
            "currency_code",
            name="uq_authority_limits_holder_period",
        ),
        CheckConstraint(
            "holder_kind IN ('person', 'role')", name="ck_authority_limits_holder"
        ),
        CheckConstraint(
            "period IN ('item', 'day', 'week', 'month', 'quarter', 'year')",
            name="ck_authority_limits_period",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    process_code: Mapped[str] = mapped_column(String(_CODE_LENGTH), nullable=False)
    holder_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    holder_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    period: Mapped[str] = mapped_column(String(16), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    #: The amount as `conditions.stored_value` writes it.
    limit_value: Mapped[object] = mapped_column(JSON, nullable=False)
    set_by: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


class ProcessDefinition(Base, TimestampMixin):
    """One draft (editable, no version) or published (fixed, numbered) definition."""

    __tablename__ = "process_definitions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_process_definitions_tenant_id"),
        UniqueConstraint(
            "tenant_id",
            "process_code",
            "version",
            name="uq_process_definitions_version",
        ),
        Index(
            "uq_process_definitions_one_draft",
            "tenant_id",
            "process_code",
            unique=True,
            postgresql_where=text("version IS NULL"),
            sqlite_where=text("version IS NULL"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    process_code: Mapped[str] = mapped_column(String(_CODE_LENGTH), nullable=False)
    version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    document: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    created_by: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    published_by: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class PutAside(Base, TimestampMixin):
    """What one person has put out of their waiting items until a day."""

    __tablename__ = "approval_put_aside"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "person_id", "item", name="uq_approval_put_aside_item"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    person_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    item: Mapped[str] = mapped_column(String(120), nullable=False)
    until: Mapped[date] = mapped_column(Date, nullable=False)


class ProcessRun(Base, TimestampMixin):
    """One item going through one pinned definition version."""

    __tablename__ = "process_runs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_process_runs_tenant_id"),
        UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_process_runs_idempotency"
        ),
        Index(
            "uq_process_runs_one_open",
            "tenant_id",
            "process_code",
            "subject_id",
            unique=True,
            # Open, or approved and not yet used.
            postgresql_where=text(
                "state = 'open' OR (state = 'completed' AND acted_at IS NULL)"
            ),
            sqlite_where=text(
                "state = 'open' OR (state = 'completed' AND acted_at IS NULL)"
            ),
        ),
        Index("ix_process_runs_tenant_state", "tenant_id", "state"),
        ForeignKeyConstraint(
            ["tenant_id", "definition_id"],
            [
                f"{SCHEMA}.process_definitions.tenant_id",
                f"{SCHEMA}.process_definitions.id",
            ],
            name="fk_process_runs_definition",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    process_code: Mapped[str] = mapped_column(String(_CODE_LENGTH), nullable=False)
    definition_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    definition_version: Mapped[int] = mapped_column(Integer, nullable=False)
    subject_type: Mapped[str] = mapped_column(String(_CODE_LENGTH), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(_SUBJECT_ID_LENGTH), nullable=False)
    content_digest: Mapped[str] = mapped_column(String(_DIGEST_LENGTH), nullable=False)
    command: Mapped[str] = mapped_column(String(_CODE_LENGTH), nullable=False)
    submitted_by: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: Claimant, creator and submitter, as person ids.
    own_people: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    #: The settings in force when the item started.
    approval_required: Mapped[bool] = mapped_column(Boolean, nullable=False)
    allow_own_approval: Mapped[bool] = mapped_column(Boolean, nullable=False)
    allow_repeat_approver: Mapped[bool] = mapped_column(Boolean, nullable=False)
    #: The facts that chose the path, kept so routing can be explained later.
    facts: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    basis: Mapped[str | None] = mapped_column(String(16), nullable=True)
    outcome_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    acted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    acted_by: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    act_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    #: What the submitting module calls this item, for lists.
    title: Mapped[str | None] = mapped_column(String(200), nullable=True)


class ProcessRunStep(Base, TimestampMixin):
    """One step of a run, copied from the pinned definition when it started."""

    __tablename__ = "process_run_steps"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "run_id", "position", name="uq_process_run_steps_position"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            [f"{SCHEMA}.process_runs.tenant_id", f"{SCHEMA}.process_runs.id"],
            name="fk_process_run_steps_run",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            [f"{SCHEMA}.approval_requests.tenant_id", f"{SCHEMA}.approval_requests.id"],
            name="fk_process_run_steps_request",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    label: Mapped[str] = mapped_column(String(200), nullable=False)
    assignees: Mapped[list[dict[str, str]]] = mapped_column(JSON, nullable=False)
    how_many: Mapped[int] = mapped_column(Integer, nullable=False)
    due_in_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    due_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    request_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    completed_by: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)


# ── Platform plane ──────────────────────────────────────────────────────────


class PlatformApprovalPolicy(Base, _PolicyColumns, TimestampMixin):
    """An immutable control-plane policy revision; tenant-free by design."""

    __tablename__ = "platform_approval_policies"
    __table_args__ = (
        UniqueConstraint(
            "policy_code",
            "version",
            name="uq_platform_approval_policies_code_version",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()


class PlatformApprovalRequest(Base, _RequestColumns, TimestampMixin):
    """One control-plane request — a fleet plan, a release, a deployment."""

    __tablename__ = "platform_approval_requests"
    __table_args__ = (
        UniqueConstraint(
            "idempotency_key",
            name="uq_platform_approval_requests_idempotency",
        ),
        Index(
            "ix_platform_approval_requests_subject",
            "subject_type",
            "subject_id",
        ),
        Index("ix_platform_approval_requests_state", "state"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()


class PlatformApprovalDecision(Base, _DecisionColumns, TimestampMixin):
    """One actor's decision on a control-plane request."""

    __tablename__ = "platform_approval_decisions"
    __table_args__ = (
        UniqueConstraint(
            "request_id",
            "level",
            "actor_id",
            name="uq_platform_approval_decisions_one_vote",
        ),
        Index("ix_platform_approval_decisions_request", "request_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    request_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.platform_approval_requests.id", ondelete="CASCADE"),
        nullable=False,
    )


class PlatformApprovalWithdrawal(Base, _WithdrawalColumns):
    """Platform withdrawal evidence; one immutable row per approved request."""

    __tablename__ = "platform_approval_withdrawals"
    __table_args__ = (
        UniqueConstraint("request_id", name="uq_platform_approval_withdrawals_request"),
        UniqueConstraint(
            "external_ref", name="uq_platform_approval_withdrawals_external_ref"
        ),
        CheckConstraint(
            "effective_at >= approved_at",
            name="ck_platform_approval_withdrawals_effective_after_approval",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    request_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(f"{SCHEMA}.platform_approval_requests.id"), nullable=False
    )


TENANT_TABLES: tuple[str, ...] = (
    "approval_policies",
    "approval_requests",
    "approval_decisions",
    "approval_withdrawals",
    "approval_delegations",
    "process_settings",
    "process_definitions",
    "process_runs",
    "process_run_steps",
    "authority_limits",
    "approval_put_aside",
)
PLATFORM_TABLES: tuple[str, ...] = (
    "platform_approval_policies",
    "platform_approval_requests",
    "platform_approval_decisions",
    "platform_approval_withdrawals",
)

__all__ = [
    "PLATFORM_TABLES",
    "SCHEMA",
    "TENANT_TABLES",
    "ApprovalDecision",
    "ApprovalDelegation",
    "ApprovalPolicy",
    "ApprovalRequest",
    "ApprovalWithdrawal",
    "AuthorityLimit",
    "PlatformApprovalDecision",
    "PlatformApprovalPolicy",
    "PlatformApprovalRequest",
    "PlatformApprovalWithdrawal",
    "ProcessDefinition",
    "ProcessRun",
    "ProcessRunStep",
    "ProcessSetting",
    "PutAside",
]


# what a merge and a retiring do with each column that may name a person
says(
    ApprovalDelegation.from_person,
    holds("approval delegation", "revoked_at IS NULL AND ends_on >= :today"),
)
says(
    ApprovalDelegation.to_person,
    holds("approval delegated to them", "revoked_at IS NULL AND ends_on >= :today"),
)
says(PutAside.person_id, ignored("history, kept in the name it was made in"))
says(ApprovalRequest.subject_id, ignored("another record, not a person"))
says(AuthorityLimit.holder_ref, holds("approval limit", "holder_kind = 'person'"))
says(ProcessRun.subject_id, ignored("another record, not a person"))

# who these name when two are put together or one is retired (party_held)
says(ProcessSetting.fallback_approver, holds("stand-in approver setting"))


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        ApprovalRequest,
        "requested_by",
        reference(
            "Asked by",
            why=(
                "Who asked for the approval; whether they may approve it themselves "
                "is decided by this, and only they cancel it."
            ),
        ),
    ),
    (
        ApprovalDecision,
        "actor_id",
        reference(
            "Decided by",
            why=(
                "Who gave the decision; one person is not counted twice on a request, "
                "and a vote in their own right counts against their limit."
            ),
        ),
    ),
    (
        ApprovalDecision,
        "delegated_from",
        reference(
            "For",
            why=(
                "Whose vote the deciding person used; it counts as theirs, so they do "
                "not decide it again and it counts against their limit."
            ),
        ),
    ),
    (
        ApprovalDelegation,
        "created_by",
        reference("Made by", why="Who made the delegation."),
    ),
    (
        ApprovalWithdrawal,
        "actor_id",
        reference(
            "Withdrawn by",
            why=(
                "Who withdrew the approval; the same withdrawal asked again by "
                "somebody else is refused."
            ),
        ),
    ),
    (
        AuthorityLimit,
        "set_by",
        reference("Set by", why="Who set the limit."),
    ),
    (
        ProcessDefinition,
        "created_by",
        reference(
            "Made by",
            why=(
                "Who saved the process; for a process as delivered, whoever first "
                "submitted something under it."
            ),
        ),
    ),
    (
        ProcessDefinition,
        "published_by",
        reference(
            "Published by",
            why="Who published the process; empty for a process as delivered.",
        ),
    ),
    (
        ProcessRunStep,
        "completed_by",
        reference(
            "Completed by",
            why=(
                "Who completed the task or gave the vote that ended the step; the "
                "expense rules for a second approver read it."
            ),
        ),
    ),
    (
        ProcessRun,
        "submitted_by",
        reference(
            "Submitted by",
            why=(
                "Who submitted it: whether they may decide or cancel it, and who is "
                "told of it, go by this."
            ),
        ),
    ),
    (
        ProcessRun,
        "acted_by",
        reference(
            "Acted by",
            why=(
                "Who pressed the command that used the approval; empty where none was "
                "named."
            ),
        ),
    ),
    (
        ProcessSetting,
        "updated_by",
        reference(
            "Changed by",
            why="Who last changed the setting, named where approval is switched off.",
        ),
    ),
    (
        PutAside,
        "person_id",
        reference(
            "Put aside by",
            why=(
                "Who put the request aside, so it is hidden from their inbox only; "
                "kept in the name it was made in."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
table_words.say(
    ApprovalPolicy,
    written_by=("dotmac_approvals.service:publish_tenant_policy_version",),
    shown=False,
    goes=("with the organisation; no program removes a policy version"),
)
