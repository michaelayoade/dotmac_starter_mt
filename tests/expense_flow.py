"""Submit and decide an expense claim the one way there is: through approvals.

Shared by the expense tests that only need a claim in a given state.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from dotmac_approvals import DecisionAction, RunState, Shown, get_run
from dotmac_approvals import module as approvals
from dotmac_approvals.models import (
    ApprovalDecision,
    ApprovalDelegation,
    ApprovalPolicy,
    ApprovalRequest,
    ApprovalWithdrawal,
    AuthorityLimit,
    ProcessDefinition,
    ProcessRun,
    ProcessRunStep,
    ProcessSetting,
)
from dotmac_expenses import (
    ApprovedLineAmount,
    PolicyContext,
    SubmissionOutcome,
    submit_claim_for_approval,
    vote_on_claim,
)
from dotmac_expenses.manifest import module as expenses
from dotmac_expenses.models import ExpenseClaim
from dotmac_kernel import commands, contributions, permissions, source_applications
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.audit_record import _steps_by_action, set_audit_person
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import AccessHold
from dotmac_kernel.settings_models import DomainSetting
from dotmac_kernel.signed_in import STAFF, SignedInPerson
from sqlalchemy import Engine, event
from sqlalchemy.orm import Session

APPROVER = uuid.UUID("00000000-0000-4000-8000-000000000001")
#: The approver's manager: a claim has a secondary approver.
SECOND = uuid.UUID("00000000-0000-4000-8000-000000000002")

APPROVAL_TABLES = tuple(
    model.__table__
    for model in (
        AuditEvent,
        DomainSetting,  # whether a secondary approver is asked
        ApprovalPolicy,
        ProcessDefinition,
        ApprovalRequest,
        ApprovalDecision,
        ApprovalWithdrawal,
        AccessHold,  # a stand-in under a hold does not count
        ApprovalDelegation,
        ProcessSetting,
        AuthorityLimit,
        ProcessRun,
        ProcessRunStep,
    )
)


class OneApprover:
    """An organisation where one person manages everyone and may approve, and
    one manager above them is the secondary approver."""

    def holds(self, person_id: uuid.UUID, permission: str) -> bool:
        return person_id in (APPROVER, SECOND)

    def holders(self, permission: str) -> frozenset[uuid.UUID]:
        return frozenset({APPROVER, SECOND})

    def person_exists(self, person_id: uuid.UUID) -> bool:
        return True

    def role_holds(self, role: str, permission: str) -> bool:
        return True

    def role_members(self, role: str) -> frozenset[uuid.UUID] | None:
        return None

    def line_above(self, person_id: uuid.UUID) -> tuple[uuid.UUID, ...]:
        if person_id == SECOND:
            return ()
        return (SECOND,) if person_id == APPROVER else (APPROVER, SECOND)


def install_approvals(monkeypatch) -> None:
    monkeypatch.setattr(source_applications, "_host_application", "starter")
    install_audit_actions(AuditActionRegistry.from_manifests([approvals]))


def sign_in(
    db: Session, tenant_id: uuid.UUID, person_id: uuid.UUID | None = None
) -> None:
    """A status of expenses moves only by a command, which asks who is there:
    somebody signed in with every right. The services' own refusals (whose
    claim, which approver) are judged as before."""
    person = person_id or uuid.uuid4()
    set_audit_person(
        db,
        person_id=person,
        name="Operator",
        tenant_id=tenant_id,
        signed_in=SignedInPerson(
            id=person,
            tenant_id=tenant_id,
            display_name="Operator",
            email=None,
            audience=STAFF,
            permissions=frozenset(),
            all_permissions=True,
        ),
    )


def install_expense_commands(monkeypatch) -> None:
    """What a composed application gives expenses' commands."""
    install_audit_actions(AuditActionRegistry.from_manifests([approvals, expenses]))
    monkeypatch.setattr(
        permissions,
        "_active_catalogue",
        permissions.PermissionCatalogue.from_manifests([approvals, expenses]),
    )
    monkeypatch.setattr(
        contributions,
        "command_ground",
        lambda name: next(
            (g for g in approvals.command_grounds if g.name == name), None
        ),
    )


def without_row_locks(monkeypatch) -> None:
    """SQLite takes no row locks, and a test keeps one transaction for what an
    application does in several. The order of locks is proven on PostgreSQL."""
    monkeypatch.setattr(commands, "_holding", lambda db: None)


@contextmanager
def arranged(db: Session, *models) -> Iterator[None]:
    """For a fixture only: rows that are already past their first status."""
    tables = [model.__table__ for model in models]
    with _steps_by_action(tables, tables):
        yield
        db.flush()


def sqlite_savepoints(engine: Engine) -> None:
    """pysqlite needs BEGIN issued by us for savepoints to roll back."""

    @event.listens_for(engine, "connect")
    def _no_implicit_begin(connection, record) -> None:
        connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _begin(connection) -> None:
        connection.exec_driver_sql("BEGIN")


def submit(
    db: Session, scope: TenantScope, claim: ExpenseClaim, at: datetime
) -> SubmissionOutcome:
    return submit_claim_for_approval(
        db,
        scope=scope,
        claim_id=claim.id,
        context=PolicyContext(),
        actor_party_id=claim.claimant_party_id,
        actor_reference="person:claimant",
        submitted_at=at,
        people=OneApprover(),
    )


def _shown(db: Session, scope: TenantScope, claim: ExpenseClaim) -> Shown:
    assert claim.approval_run_id is not None
    return get_run(db, tenant_id=scope.tenant_id, run_id=claim.approval_run_id).shown


def decide(
    db: Session,
    scope: TenantScope,
    claim: ExpenseClaim,
    at: datetime,
    *,
    reject_reason: str | None = None,
    approved_lines: tuple[ApprovedLineAmount, ...] = (),
) -> None:
    """The approver's vote and, where the run then asks one, the secondary's."""
    for actor in (APPROVER, SECOND):
        vote_on_claim(
            db,
            scope=scope,
            claim_id=claim.id,
            shown=_shown(db, scope, claim),
            vote=DecisionAction.APPROVE
            if reject_reason is None
            else DecisionAction.REJECT,
            context=PolicyContext(),
            actor_party_id=actor,
            actor_reference="person:approver",
            decided_at=at,
            people=OneApprover(),
            reason=reject_reason,
            approved_lines=approved_lines if actor == APPROVER else (),
        )
        assert claim.approval_run_id is not None
        run = get_run(db, tenant_id=scope.tenant_id, run_id=claim.approval_run_id)
        if run.state != RunState.OPEN:
            return
