"""Tenant-plane processes: settings, versioned definitions and runs.

As in `service`, every function adds and flushes and never commits; the audit
line is written in the same transaction as the change it records.

Lock order: the RUN row first, then its approval request, then (in the
assembly) the owner's own record. Every command that changes a run takes that
first lock, so two final votes, a vote and a cancel, or a reassign and a vote
are serialised.

This module never performs the act. `take_clearance` marks the run as acted and
returns a `Clearance`; the caller runs the owner's command in the same
transaction, so a refused command leaves the approval standing and unacted.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import running_job
from dotmac_kernel.money import Money
from dotmac_kernel.page_addresses import page_of
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_approvals.authority import (
    OverAuthorityLimit,
    check_limited_fact,
    covers,
    load_amount,
)
from dotmac_approvals.conditions import (
    FactValue,
    InvalidFacts,
    check_facts,
    holds,
    stored_value,
)
from dotmac_approvals.contracts import (
    ApprovalError,
    ApprovalState,
    ContentChanged,
    DecisionAction,
    DelegationRefused,
    DuplicateDecision,
    NotEligible,
    NotRequester,
    PermissionRefused,
    ReasonRequired,
    SelfApprovalRefused,
    validate_digest,
)
from dotmac_approvals.definition_checks import (
    check_definition,
    check_shape,
    different_person_notes,
    has_approval,
    named_people,
    unapproved_paths,
)
from dotmac_approvals.delegations import (
    active_delegators,
    delegation_is_recorded,
    stand_ins,
)
from dotmac_approvals.limits import authority_refusal, list_authority_limits
from dotmac_approvals.models import (
    ApprovalDecision,
    ApprovalRequest,
    ProcessDefinition,
    ProcessRun,
    ProcessRunStep,
    ProcessSetting,
)
from dotmac_approvals.organisation_time import organisation_today, organisation_zone
from dotmac_approvals.process_contracts import (
    CHANGED,
    MANAGE_RUNS_PERMISSION,
    MANAGE_SETTINGS_PERMISSION,
    PUBLISH_PERMISSION,
    SUBMITTER,
    AboveApproved,
    Basis,
    BlockedStep,
    Clearance,
    Definition,
    InvalidDefinition,
    People,
    ProcessDeclaration,
    ProcessSettings,
    Published,
    RunNotFound,
    RunRefused,
    RunState,
    RunView,
    SettingsSaved,
    Shown,
    StepKind,
    StepRecord,
    StepState,
    StepView,
    SwitchedOff,
    WaitingItem,
    Who,
    WhoKind,
    definition_document,
    definition_from_document,
)
from dotmac_approvals.registry import line_manager_sources, registered_processes
from dotmac_approvals.service import database_now


def _now() -> datetime:
    return datetime.now(UTC)


def _require(people: People, person_id: UUID, permission: str) -> None:
    if not people.holds(person_id, permission):
        raise PermissionRefused(f"{permission} is required")


def _audit(
    db: Session,
    tenant_id: UUID,
    actor: UUID | None,
    action: str,
    entity_type: str,
    entity_id: str,
    details: dict[str, object],
) -> None:
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="user" if actor else "system",
        actor_id=str(actor) if actor else "approvals",
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        details=details,
    )


# ── Reads for another module's pages ────────────────────────────────────────
# None asks a right: the caller asks its own, as before it shows any of it.


def approval_steps(
    db: Session, *, tenant_id: UUID, run_id: UUID, limit: int, offset: int
) -> tuple[StepRecord, ...]:
    """The approval steps of one run, the last first."""
    rows = db.execute(
        select(ProcessRunStep, ProcessRun.created_at)
        .join(
            ProcessRun,
            (ProcessRun.tenant_id == ProcessRunStep.tenant_id)
            & (ProcessRun.id == ProcessRunStep.run_id),
        )
        .where(
            ProcessRunStep.tenant_id == tenant_id,
            ProcessRunStep.run_id == run_id,
            ProcessRunStep.kind == StepKind.APPROVAL,
        )
        .order_by(ProcessRunStep.position.desc())
        .limit(limit)
        .offset(offset)
    )
    return tuple(
        StepRecord(
            id=step.id,
            position=step.position,
            kind=StepKind(step.kind),
            label=step.label,
            state=StepState(step.state),
            assignees=tuple(Who(WhoKind(a["kind"]), a["ref"]) for a in step.assignees),
            completed_by=step.completed_by,
            completed_at=step.completed_at,
            note=step.note,
            sent_at=sent_at,
        )
        for step, sent_at in rows
    )


def run_fact(db: Session, *, tenant_id: UUID, run_id: UUID, name: str) -> object | None:
    """One fact a run was started with, as it kept it; ``None`` only for a fact
    the run doesn't hold. A run that isn't there, or is another company's,
    raises ``RunNotFound``: it never reads as "not asked". One fact at a time:
    a module reads its own."""
    facts = db.scalar(
        select(ProcessRun.facts).where(
            ProcessRun.tenant_id == tenant_id, ProcessRun.id == run_id
        )
    )
    if facts is None:  # the column is never empty on a run
        raise RunNotFound(f"no run {run_id}")
    return facts.get(name)


def approval_switched_off(
    db: Session, *, tenant_id: UUID, declaration: ProcessDeclaration
) -> SwitchedOff | None:
    """Who switched this process's approval off and when; ``None`` while the
    organisation has stored no such choice."""
    row = _setting_row(db, tenant_id, declaration.code)
    if row is None or row.approval_required:
        return None
    return SwitchedOff(id=row.id, at=row.updated_at, by=row.updated_by)


# ── Settings ────────────────────────────────────────────────────────────────


def _setting_row(
    db: Session, tenant_id: UUID, code: str, *, lock: bool = False
) -> ProcessSetting | None:
    query = select(ProcessSetting).where(
        ProcessSetting.tenant_id == tenant_id,
        ProcessSetting.process_code == code,
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalars(query).one_or_none()


def _settings_of(row: ProcessSetting) -> ProcessSettings:
    return ProcessSettings(
        row.approval_required,
        row.allow_own_approval,
        row.allow_repeat_approver,
        row.require_approver_limit,
        row.fallback_approver,
        AboveApproved(row.above_approved),
        row.skip_within_approved,
    )


def get_settings(
    db: Session, *, tenant_id: UUID, declaration: ProcessDeclaration
) -> ProcessSettings:
    """The organisation's settings, or the declaration's defaults."""
    row = _setting_row(db, tenant_id, declaration.code)
    return declaration.default_settings if row is None else _settings_of(row)


def set_settings(
    db: Session,
    *,
    tenant_id: UUID,
    declaration: ProcessDeclaration,
    settings: ProcessSettings,
    changed_by: UUID,
    people: People,
) -> SettingsSaved:
    """Change a process's settings. Applies to items started afterwards.

    Switching on "a different person on every step" succeeds with notes naming
    any step of the current definition that could then not be filled."""
    _require(people, changed_by, MANAGE_SETTINGS_PERMISSION)
    fallback = settings.fallback_approver
    if fallback is not None and not people.person_exists(fallback):
        raise InvalidDefinition(f"there is no person {fallback}")
    if settings.require_approver_limit and declaration.limited_fact is None:
        raise InvalidDefinition(f"{declaration.code} declares no amount to limit")
    if settings.approval_required:
        _, definition = get_definition(db, tenant_id=tenant_id, declaration=declaration)
        if not all(no or has_approval(steps) for steps, no in definition.routes):
            raise InvalidDefinition(
                "publish a version with an approval step, or the mark 'no approval "
                "needed', on every path before requiring approval"
            )
    # The row is locked before the old value is read.
    row = _setting_row(db, tenant_id, declaration.code, lock=True)
    if row is None:
        defaults = declaration.default_settings
        try:
            with conflict_savepoint(db):
                db.add(
                    ProcessSetting(
                        tenant_id=tenant_id,
                        process_code=declaration.code,
                        approval_required=defaults.approval_required,
                        allow_own_approval=defaults.allow_own_approval,
                        allow_repeat_approver=defaults.allow_repeat_approver,
                        require_approver_limit=defaults.require_approver_limit,
                        fallback_approver=defaults.fallback_approver,
                        above_approved=str(defaults.above_approved),
                        skip_within_approved=defaults.skip_within_approved,
                        updated_by=changed_by,
                    )
                )
                db.flush()
        except IntegrityError:
            pass  # somebody else created it; lock theirs
        row = _setting_row(db, tenant_id, declaration.code, lock=True)
        if row is None:
            raise RunRefused("the settings changed while being saved; try again")
    old = _settings_of(row)
    row.approval_required = settings.approval_required
    row.allow_own_approval = settings.allow_own_approval
    row.allow_repeat_approver = settings.allow_repeat_approver
    row.require_approver_limit = settings.require_approver_limit
    row.fallback_approver = settings.fallback_approver
    row.above_approved = str(settings.above_approved)
    row.skip_within_approved = settings.skip_within_approved
    row.updated_by = changed_by
    db.flush()
    _audit(
        db,
        tenant_id,
        changed_by,
        "approvals.settings_changed",
        "approvals.process",
        declaration.code,
        {
            "old_approval_required": old.approval_required,
            "old_allow_own_approval": old.allow_own_approval,
            "approval_required": settings.approval_required,
            "allow_own_approval": settings.allow_own_approval,
            "old_allow_repeat_approver": old.allow_repeat_approver,
            "allow_repeat_approver": settings.allow_repeat_approver,
            "old_require_approver_limit": old.require_approver_limit,
            "require_approver_limit": settings.require_approver_limit,
            "old_fallback_approver": str(old.fallback_approver or ""),
            "fallback_approver": str(settings.fallback_approver or ""),
            "old_above_approved": str(old.above_approved),
            "above_approved": str(settings.above_approved),
            "old_skip_within_approved": old.skip_within_approved,
            "skip_within_approved": settings.skip_within_approved,
        },
    )
    notes: tuple[str, ...] = ()
    if old.allow_repeat_approver and not settings.allow_repeat_approver:
        _, definition = get_definition(db, tenant_id=tenant_id, declaration=declaration)
        notes = different_person_notes(definition, declaration, people)
    return SettingsSaved(settings, notes)


# ── Definitions ─────────────────────────────────────────────────────────────


def _draft(
    db: Session, tenant_id: UUID, code: str, *, lock: bool = True
) -> ProcessDefinition | None:
    query = select(ProcessDefinition).where(
        ProcessDefinition.tenant_id == tenant_id,
        ProcessDefinition.process_code == code,
        ProcessDefinition.version.is_(None),
    )
    if lock:
        query = query.with_for_update()
    return db.scalars(query.execution_options(populate_existing=True)).one_or_none()


def _latest_published(
    db: Session, tenant_id: UUID, code: str
) -> ProcessDefinition | None:
    return db.scalars(
        select(ProcessDefinition)
        .where(
            ProcessDefinition.tenant_id == tenant_id,
            ProcessDefinition.process_code == code,
            ProcessDefinition.version.is_not(None),
        )
        .order_by(ProcessDefinition.version.desc())
        .limit(1)
    ).one_or_none()


def get_definition(
    db: Session, *, tenant_id: UUID, declaration: ProcessDeclaration
) -> tuple[int | None, Definition]:
    """The definition new items would start on. Version None: the declared
    default, not yet used."""
    row = _latest_published(db, tenant_id, declaration.code)
    if row is None:
        return None, declaration.default_definition
    return row.version, definition_from_document(row.document, declaration)


def get_draft(
    db: Session, *, tenant_id: UUID, declaration: ProcessDeclaration
) -> Definition | None:
    row = _draft(db, tenant_id, declaration.code, lock=False)
    if row is None:
        return None
    return definition_from_document(row.document, declaration)


def save_draft(
    db: Session,
    *,
    tenant_id: UUID,
    declaration: ProcessDeclaration,
    definition: Definition,
    saved_by: UUID,
    people: People,
) -> None:
    """Create or replace the one draft. Checked when published, not here."""
    _require(people, saved_by, PUBLISH_PERMISSION)
    row = _draft(db, tenant_id, declaration.code)
    if row is None:
        row = ProcessDefinition(
            tenant_id=tenant_id,
            process_code=declaration.code,
            created_by=saved_by,
        )
        db.add(row)
    row.document = definition_document(definition)
    db.flush()


def discard_draft(
    db: Session,
    *,
    tenant_id: UUID,
    declaration: ProcessDeclaration,
    discarded_by: UUID,
    people: People,
) -> None:
    _require(people, discarded_by, PUBLISH_PERMISSION)
    row = _draft(db, tenant_id, declaration.code)
    if row is not None:
        db.delete(row)
        db.flush()


def publish_definition(
    db: Session,
    *,
    tenant_id: UUID,
    declaration: ProcessDeclaration,
    published_by: UUID,
    people: People,
) -> Published:
    """Number the draft and fix it. A published version is never edited."""
    _require(people, published_by, PUBLISH_PERMISSION)
    row = _draft(db, tenant_id, declaration.code)
    if row is None:
        raise InvalidDefinition("there is no draft to publish")
    definition = definition_from_document(row.document, declaration)
    notes = check_definition(
        definition,
        declaration,
        get_settings(db, tenant_id=tenant_id, declaration=declaration),
        people,
        published_by=published_by,
    )
    highest = db.scalar(
        select(func.max(ProcessDefinition.version)).where(
            ProcessDefinition.tenant_id == tenant_id,
            ProcessDefinition.process_code == declaration.code,
        )
    )
    version = (highest or 0) + 1
    row.version = version
    row.published_by = published_by
    row.published_at = _now()
    db.flush()
    _audit(
        db,
        tenant_id,
        published_by,
        "approvals.definition_published",
        "approvals.process",
        declaration.code,
        {
            "version": version,
            "no_approval_paths": list(unapproved_paths(definition)),
        },
    )
    return Published(version, notes)


def _pinned_definition(
    db: Session, tenant_id: UUID, declaration: ProcessDeclaration, actor: UUID
) -> ProcessDefinition:
    """The newest published row, storing the declared default on first use."""
    row = _latest_published(db, tenant_id, declaration.code)
    if row is not None:
        return row
    check_shape(declaration.default_definition, declaration)
    row = ProcessDefinition(
        tenant_id=tenant_id,
        process_code=declaration.code,
        version=1,
        document=definition_document(declaration.default_definition),
        created_by=actor,
        published_at=_now(),
    )
    try:
        with conflict_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError:
        stored = _latest_published(db, tenant_id, declaration.code)
        if stored is None:
            raise
        return stored
    return row


# ── Runs ────────────────────────────────────────────────────────────────────


def _lock_run(db: Session, tenant_id: UUID, run_id: UUID) -> ProcessRun:
    run = db.scalars(
        select(ProcessRun)
        .where(ProcessRun.tenant_id == tenant_id, ProcessRun.id == run_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if run is None:
        raise RunNotFound(f"no run {run_id}")
    return run


def _open_run(db: Session, tenant_id: UUID, run_id: UUID) -> ProcessRun:
    run = _lock_run(db, tenant_id, run_id)
    if run.state != RunState.OPEN:
        raise RunRefused(f"run {run_id} is {run.state}")
    return run


def _shown_run(
    db: Session, tenant_id: UUID, subject_id: str, shown: Shown
) -> ProcessRun:
    """Lock the open run a person was looking at, if it is still what they saw."""
    run = _lock_run(db, tenant_id, shown.run_id)
    if (
        run.subject_id != subject_id
        or run.content_digest != shown.content_digest
        or run.state != RunState.OPEN
        or all(
            step.position != shown.position or step.state != StepState.OPEN
            for step in _steps(db, run)
        )
    ):
        raise ContentChanged(CHANGED)
    return run


def _cancellable_run(db: Session, tenant_id: UUID, run_id: UUID) -> ProcessRun:
    run = _lock_run(db, tenant_id, run_id)
    unused = run.state == RunState.COMPLETED and run.acted_at is None
    if run.state != RunState.OPEN and not unused:
        raise RunRefused(
            f"run {run_id} is {run.state}"
            + (" and already acted on" if run.acted_at is not None else "")
        )
    return run


def _steps(db: Session, run: ProcessRun) -> list[ProcessRunStep]:
    return list(
        db.scalars(
            select(ProcessRunStep)
            .where(
                ProcessRunStep.tenant_id == run.tenant_id,
                ProcessRunStep.run_id == run.id,
            )
            .order_by(ProcessRunStep.position)
            .execution_options(populate_existing=True)
        )
    )


def _current(steps: list[ProcessRunStep]) -> ProcessRunStep:
    for step in steps:
        if step.state == StepState.OPEN:
            return step
    raise RunRefused("the run has no open step")


def _check_declaration(run: ProcessRun, declaration: ProcessDeclaration) -> None:
    if run.process_code != declaration.code:
        raise RunRefused(f"run {run.id} is not a {declaration.code} run")


def _request(db: Session, run: ProcessRun, step: ProcessRunStep) -> ApprovalRequest:
    return db.scalars(
        select(ApprovalRequest)
        .where(
            ApprovalRequest.tenant_id == run.tenant_id,
            ApprovalRequest.id == step.request_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one()


def _votes(
    db: Session, run: ProcessRun, step: ProcessRunStep
) -> list[ApprovalDecision]:
    return list(
        db.scalars(
            select(ApprovalDecision).where(
                ApprovalDecision.tenant_id == run.tenant_id,
                ApprovalDecision.request_id == step.request_id,
            )
        )
    )


def _own(run: ProcessRun) -> frozenset[UUID]:
    return frozenset(UUID(value) for value in run.own_people)


def _members(assignees: list[dict[str, str]], people: People) -> frozenset[UUID]:
    found: set[UUID] = set()
    for entry in assignees:
        if entry["kind"] == WhoKind.PERSON:
            found.add(UUID(entry["ref"]))
        else:
            found.update(people.role_members(entry["ref"]) or ())
    return frozenset(found)


def _able(
    run: ProcessRun,
    kind: str,
    assignees: list[dict[str, str]],
    declaration: ProcessDeclaration,
    people: People,
) -> frozenset[UUID]:
    """Who could act in their own right."""
    able = _members(assignees, people)
    if kind == StepKind.APPROVAL:
        able = frozenset(p for p in able if people.holds(p, declaration.act_permission))
        if not run.allow_own_approval:
            able -= _own(run)
    return able


def _spent(db: Session, run: ProcessRun, step: ProcessRunStep) -> frozenset[UUID]:
    """Everyone who may not decide this step: whoever voted on it or was voted
    for, and, where the process wants different people, on any step of the run."""
    query = (
        select(ApprovalDecision)
        .join(
            ProcessRunStep,
            (ProcessRunStep.tenant_id == ApprovalDecision.tenant_id)
            & (ProcessRunStep.request_id == ApprovalDecision.request_id),
        )
        .where(
            ProcessRunStep.tenant_id == run.tenant_id,
            ProcessRunStep.run_id == run.id,
        )
    )
    if run.allow_repeat_approver:
        query = query.where(ProcessRunStep.position == step.position)
    return frozenset(
        person
        for vote in db.scalars(query)
        for person in (vote.actor_id, vote.delegated_from)
        if person is not None
    )


def _reachable(
    db: Session,
    run: ProcessRun,
    step: ProcessRunStep,
    assignees: list[dict[str, str]],
    declaration: ProcessDeclaration,
    people: People,
) -> tuple[int, str | None]:
    """How many the step can still count: approvals cast plus those able who are
    not used up, and why a limit rules any of them out. Shared by reassign and
    the blocked list."""
    able = _able(run, step.kind, assignees, declaration, people)
    roles = [a["ref"] for a in assignees if a["kind"] == WhoKind.ROLE]
    empty = None
    if (
        roles
        and len(roles) == len(assignees)
        and not any(people.role_members(role) for role in roles)
    ):
        empty = f"Nobody holds the role {', '.join(roles)}."
    if step.kind != StepKind.APPROVAL:
        return len(able), empty
    refused: list[str] = []
    within: set[UUID] = set()
    for person in sorted(able, key=str):
        refusal = authority_refusal(
            db,
            tenant_id=run.tenant_id,
            declaration=declaration,
            facts=run.facts,
            person_id=person,
            people=people,
            run_id=run.id,
        )
        if refusal:
            refused.append(refusal)
        else:
            within.add(person)
    cast = {
        vote.actor_id
        for vote in _votes(db, run, step)
        if vote.action == str(DecisionAction.APPROVE)
    }
    return (
        len(cast) + len(within - _spent(db, run, step)),
        empty or (refused[0] if refused else None),
    )


def _advance(db: Session, run: ProcessRun, steps: list[ProcessRunStep]) -> None:
    step = next((s for s in steps if s.state == StepState.WAITING), None)
    if step is None:
        approved = any(
            s.kind == StepKind.APPROVAL and s.state == StepState.DONE for s in steps
        )
        run.state = RunState.COMPLETED
        if approved:
            run.basis = Basis.APPROVED
        elif run.basis != Basis.ALREADY_APPROVED:
            run.basis = Basis.NOT_NEEDED
        run.completed_at = _now()
        db.flush()
        return
    step.state = StepState.OPEN
    if step.due_in_days is not None:
        today = organisation_today(db, run.tenant_id)
        step.due_on = today + timedelta(days=step.due_in_days)
    if step.kind == StepKind.APPROVAL:
        request = ApprovalRequest(
            tenant_id=run.tenant_id,
            definition_id=run.definition_id,
            subject_type=run.subject_type,
            subject_id=run.subject_id,
            content_digest=run.content_digest,
            requested_by=run.submitted_by,
            state=str(ApprovalState.PENDING),
            current_level=step.position,
            idempotency_key=f"run:{run.id}:{step.position}",
        )
        db.add(request)
        db.flush()
        step.request_id = request.id
    db.flush()


def _view(db: Session, run: ProcessRun) -> RunView:
    steps = _steps(db, run)
    return RunView(
        id=run.id,
        process_code=run.process_code,
        subject_type=run.subject_type,
        subject_id=run.subject_id,
        content_digest=run.content_digest,
        command=run.command,
        submitted_by=run.submitted_by,
        state=RunState(run.state),
        basis=Basis(run.basis) if run.basis else None,
        definition_version=run.definition_version,
        current_position=next(
            (s.position for s in steps if s.state == StepState.OPEN), None
        )
        if run.state == RunState.OPEN
        else None,
        outcome_reason=run.outcome_reason,
        acted_at=run.acted_at,
        steps=tuple(
            StepView(
                position=s.position,
                kind=StepKind(s.kind),
                label=s.label,
                state=StepState(s.state),
                assignees=tuple(Who(WhoKind(a["kind"]), a["ref"]) for a in s.assignees),
                how_many=s.how_many,
                due_on=s.due_on,
                completed_by=s.completed_by,
                note=s.note,
            )
            for s in steps
        ),
    )


def record_amounts(
    db: Session,
    *,
    tenant_id: UUID,
    run_id: UUID,
    actor_id: UUID,
    position: int,
    lines: list[dict[str, str | None]],
) -> None:
    """The allowed amounts an approving vote saw, and what it allowed."""
    _audit(
        db,
        tenant_id,
        actor_id,
        "approvals.amounts_allowed",
        "approvals.process_run",
        str(run_id),
        {"position": position, "lines": lines},
    )


def lock_run(db: Session, *, tenant_id: UUID, run_id: UUID) -> RunView:
    """The run, held unchanged until the transaction ends. For an owner bringing
    its record into line with a run; lock the run before the record."""
    return _view(db, _lock_run(db, tenant_id, run_id))


def get_run(db: Session, *, tenant_id: UUID, run_id: UUID) -> RunView:
    run = db.scalars(
        select(ProcessRun).where(
            ProcessRun.tenant_id == tenant_id, ProcessRun.id == run_id
        )
    ).one_or_none()
    if run is None:
        raise RunNotFound(f"no run {run_id}")
    return _view(db, run)


def approved_by(db: Session, *, tenant_id: UUID, run_id: UUID) -> frozenset[UUID]:
    """Whose votes approved a run: everybody who approved, or was approved for.

    Empty unless the run ended approved by a vote and every such approval still
    stands: one that needed none, or was skipped, was approved by nobody."""
    run = db.scalars(
        select(ProcessRun).where(
            ProcessRun.tenant_id == tenant_id, ProcessRun.id == run_id
        )
    ).one_or_none()
    if run is None or run.state != RunState.COMPLETED or run.basis != Basis.APPROVED:
        return frozenset()
    found: set[UUID] = set()
    for step in _steps(db, run):
        if step.kind != StepKind.APPROVAL or step.state != StepState.DONE:
            continue
        if _request(db, run, step).state != str(ApprovalState.APPROVED):
            return frozenset()
        for vote in _votes(db, run, step):
            if vote.action == str(DecisionAction.APPROVE):
                found.update(p for p in (vote.actor_id, vote.delegated_from) if p)
    return frozenset(found)


def _turned_down_before(
    db: Session, tenant_id: UUID, code: str, subject_id: str
) -> bool:
    return (
        db.scalars(
            select(ProcessRun.id)
            .where(
                ProcessRun.tenant_id == tenant_id,
                ProcessRun.process_code == code,
                ProcessRun.subject_id == subject_id,
                ProcessRun.state.in_((RunState.REJECTED, RunState.SENT_BACK)),
            )
            .limit(1)
        ).first()
        is not None
    )


_MANAGERS = (WhoKind.LINE_MANAGER, WhoKind.MANAGER_WITH_AUTHORITY)


def _manager_cannot(
    db: Session,
    tenant_id: UUID,
    declaration: ProcessDeclaration,
    settings: ProcessSettings,
    kind: StepKind,
    facts: Mapping[str, object],
    of_person: UUID,
    manager: UUID | None,
    items_own: frozenset[UUID],
    placed: set[UUID],
    people: People,
) -> str | None:
    """Why the line manager cannot take a step, or None when they can."""
    if manager is None:
        return f"{of_person} has no manager"
    if manager == of_person:
        return f"{of_person} is recorded as their own manager"
    if kind is not StepKind.APPROVAL:
        return None
    theirs = f"the manager of {of_person}"
    if not (
        people.person_exists(manager)
        and people.holds(manager, declaration.act_permission)
    ):
        return f"{theirs} may not approve it"
    if manager in items_own and not settings.allow_own_approval:
        return f"{theirs} cannot approve their own item"
    if manager in placed and not settings.allow_repeat_approver:
        return f"{theirs} already decides an earlier step"
    if authority_refusal(
        db,
        tenant_id=tenant_id,
        declaration=declaration,
        facts=facts,
        person_id=manager,
        people=people,
    ):
        return f"{theirs} may not approve this amount"
    return None


def _line_manager(people: People, of_person: UUID) -> UUID | None:
    line = people.line_above(of_person)
    return line[0] if line else None


def _manager_with_authority(
    db: Session,
    tenant_id: UUID,
    declaration: ProcessDeclaration,
    facts: Mapping[str, object],
    of_person: UUID,
    excluded: frozenset[UUID],
    people: People,
) -> UUID:
    """Walk up from a person to the first manager who may approve the item:
    holds the permission, is not one of its own people, and is within their
    authority limits. Refuses, rather than leaving a step nobody can take."""
    seen = {of_person}
    reason = "there is no manager above them"
    for person in people.line_above(of_person):
        if person in seen:
            continue
        seen.add(person)
        if person not in excluded and people.holds(person, declaration.act_permission):
            refusal = authority_refusal(
                db,
                tenant_id=tenant_id,
                declaration=declaration,
                facts=facts,
                person_id=person,
                people=people,
            )
            if refusal is None:
                return person
            # No limit figure here: the submitter is not told other people's.
            reason = "it is beyond the limits of those who may approve"
        else:
            reason = "nobody further up may approve it"
    missing = sorted(
        limit.holder.ref
        for limit in list_authority_limits(
            db, tenant_id=tenant_id, declaration=declaration
        )
        if limit.holder.kind is WhoKind.ROLE
        and people.role_members(limit.holder.ref) is None
    )
    if missing:
        reason = f"a limit names a role that does not exist: {', '.join(missing)}"
    raise OverAuthorityLimit(
        f"no manager above {of_person} can approve this {declaration.code} item; "
        f"{reason}"
    )


def _check_fallback(
    db: Session,
    tenant_id: UUID,
    declaration: ProcessDeclaration,
    settings: ProcessSettings,
    kind: StepKind,
    facts: Mapping[str, object],
    items_own: frozenset[UUID],
    placed: set[UUID],
    why: str,
    people: People,
) -> None:
    """The stand-in approver must be able to take this item, or nobody can."""
    person = settings.fallback_approver
    if kind is not StepKind.APPROVAL or person is None:
        return
    reason = None
    if not (
        people.person_exists(person)
        and people.holds(person, declaration.act_permission)
    ):
        reason = "may not approve it"
    elif person in items_own and not settings.allow_own_approval:
        reason = "cannot approve their own item"
    elif person in placed and not settings.allow_repeat_approver:
        reason = "already decides an earlier step"
    elif authority_refusal(
        db,
        tenant_id=tenant_id,
        declaration=declaration,
        facts=facts,
        person_id=person,
        people=people,
    ):
        reason = "is over their authority limit"
    if reason:
        raise RunRefused(f"{why}, and the approver set for that case {reason}")


def start_run(
    db: Session,
    *,
    tenant_id: UUID,
    declaration: ProcessDeclaration,
    subject_id: str,
    content_digest: str,
    command: str,
    submitted_by: UUID,
    own_people: Mapping[str, UUID],
    facts: Mapping[str, FactValue],
    idempotency_key: str,
    people: People,
    line_manager_of: UUID | None = None,
    chosen_people: Mapping[str, UUID] | None = None,
    title: str | None = None,
    approval_asked: bool = False,
) -> RunView:
    """Submit an item. The owning module has already checked it and supplies the
    facts and the digest of exactly this content.

    `own_people` names every declared own person except the submitter.
    `line_manager_of` says whose manager a line-manager step means; the
    submitter's when omitted.

    `chosen_people` names the people this submission chose, for steps that ask
    for one. A path that asks and is not told is refused, and so is a choice the
    path would not use: nobody's choice is silently ignored.

    `approval_asked` says a rule of the calling module asks for approval of
    this item, so an amount approved before does not stand in for it.
    """
    validate_digest(content_digest)
    if command not in declaration.commands:
        raise RunRefused(f"{declaration.code} does not declare command {command!r}")
    if set(own_people) != set(declaration.own_people) - {SUBMITTER}:
        raise InvalidFacts("every declared own person must be named, and no others")

    existing = db.scalars(
        select(ProcessRun).where(
            ProcessRun.tenant_id == tenant_id,
            ProcessRun.idempotency_key == idempotency_key,
        )
    ).one_or_none()
    if existing is not None:
        if (
            existing.process_code,
            existing.subject_id,
            existing.content_digest,
            existing.command,
            existing.submitted_by,
            existing.own_people,
        ) != (
            declaration.code,
            subject_id,
            content_digest,
            command,
            submitted_by,
            sorted(str(p) for p in {submitted_by, *own_people.values()}),
        ):
            raise ContentChanged(
                f"idempotency key {idempotency_key!r} was used for another submission"
            )
        return _view(db, existing)

    settings = get_settings(db, tenant_id=tenant_id, declaration=declaration)
    stored = _pinned_definition(db, tenant_id, declaration, submitted_by)
    definition = definition_from_document(stored.document, declaration)
    # Published against an earlier release of the declaration, perhaps.
    check_shape(definition, declaration)
    check_facts(facts, declaration.fact_map, definition.conditions)
    check_limited_fact(declaration.limited_fact, facts)
    chosen, no_approval = next(
        (
            (path.steps, path.no_approval_needed)
            for path in definition.paths
            if all(holds(condition, facts) for condition in path.when)
        ),
        (definition.otherwise, definition.otherwise_no_approval),
    )
    covered = False
    before = declaration.approved_before_fact
    if before is not None and before in facts:
        covered = covers(
            facts[before],
            facts[declaration.limited_fact or ""],
        )
        if not covered:
            if settings.above_approved is AboveApproved.REFUSE:
                raise RunRefused("this is above the amount already approved for it")
            covered = settings.above_approved is AboveApproved.ALLOW
        covered = (
            covered
            and settings.skip_within_approved
            and not approval_asked
            # Once turned down, somebody looks again whatever the amount.
            and not _turned_down_before(db, tenant_id, declaration.code, subject_id)
        )
    needs_approval = settings.approval_required and not covered

    if needs_approval and not (no_approval or has_approval(chosen)):
        raise RunRefused(
            "approval is required but the published definition has no approval "
            "step for this item; publish a new version"
        )

    if (
        line_manager_of is None
        and any(who.kind in _MANAGERS for s in chosen for who in s.who)
        and any(person != submitted_by for person in own_people.values())
    ):
        raise InvalidFacts(
            "say whose line manager decides: the item is not only the submitter's"
        )

    picked = dict(chosen_people or {})
    asked = {
        who.ref for step in chosen for who in step.who if who.kind is WhoKind.CHOSEN
    }
    if set(picked) != asked:
        raise RunRefused(
            f"this item's path asks for {sorted(asked)} to be chosen and was "
            f"given {sorted(picked)}"
        )
    items_own = frozenset({submitted_by, *own_people.values()})
    for step in chosen:
        if step.kind is not StepKind.APPROVAL or not needs_approval:
            continue
        for who in step.who:
            if who.kind is not WhoKind.CHOSEN:
                continue
            person = picked[who.ref]
            if not (
                people.person_exists(person)
                and people.holds(person, declaration.act_permission)
            ):
                raise RunRefused(f"{person} cannot approve a {declaration.code} item")
            refusal = authority_refusal(
                db,
                tenant_id=tenant_id,
                declaration=declaration,
                facts={code: stored_value(value) for code, value in facts.items()},
                person_id=person,
                people=people,
            )
            if refusal:
                raise OverAuthorityLimit(f"{person} cannot approve this: {refusal}")
            if person in items_own and not settings.allow_own_approval:
                raise SelfApprovalRefused("you cannot choose yourself to approve")

    # Who each step is assigned to, settled before anything is written so that a
    # refusal leaves nothing behind.
    subject_person = line_manager_of or submitted_by
    manager = _line_manager(people, subject_person)
    stored_facts = {code: stored_value(value) for code, value in facts.items()}
    plan: list[list[dict[str, str]]] = []
    #: whom the manager steps were put to; None: nobody up the line
    reached: set[UUID | None] = set()
    unfilled: dict[int, str] = {}
    placed: set[UUID] = set()
    for position, step in enumerate(chosen, start=1):
        skipped = step.kind is StepKind.APPROVAL and not needs_approval
        waits = declaration.waits_when_nobody and step.kind is StepKind.APPROVAL
        assignees: list[dict[str, str]] = []
        no_manager: str | None = None
        for who in step.who:
            if who.kind is WhoKind.CHOSEN:
                if who.ref in picked:
                    assignees.append(
                        {"kind": str(WhoKind.PERSON), "ref": str(picked[who.ref])}
                    )
            elif who.kind is WhoKind.MANAGER_WITH_AUTHORITY:
                if skipped:
                    continue
                excluded = set() if settings.allow_own_approval else set(items_own)
                if not settings.allow_repeat_approver:
                    excluded |= placed
                try:
                    found = _manager_with_authority(
                        db,
                        tenant_id,
                        declaration,
                        stored_facts,
                        subject_person,
                        frozenset(excluded),
                        people,
                    )
                except OverAuthorityLimit as refused:
                    reached.add(None)
                    # nobody further up: the approver set for that case, who is
                    # never one of the item's own people nor on an earlier step
                    why = str(refused)
                    stand_in = settings.fallback_approver
                    if stand_in is not None and stand_in not in items_own | placed:
                        try:
                            _check_fallback(
                                db,
                                tenant_id,
                                declaration,
                                settings,
                                step.kind,
                                stored_facts,
                                items_own,
                                placed,
                                why,
                                people,
                            )
                        except RunRefused as unusable:
                            why = str(unusable)
                        else:
                            assignees.append(
                                {"kind": str(WhoKind.PERSON), "ref": str(stand_in)}
                            )
                            continue
                    if not waits:
                        raise OverAuthorityLimit(
                            f"{why}; choose an approver"
                        ) from refused
                    unfilled[position] = why.split("; ", 1)[-1] + "; choose an approver"
                    continue
                reached.add(found)
                assignees.append({"kind": str(WhoKind.PERSON), "ref": str(found)})
            elif who.kind is WhoKind.LINE_MANAGER:
                if skipped:
                    continue
                reached.add(manager)
                no_manager = _manager_cannot(
                    db,
                    tenant_id,
                    declaration,
                    settings,
                    step.kind,
                    stored_facts,
                    subject_person,
                    manager,
                    items_own,
                    placed,
                    people,
                )
                stand_in = manager if no_manager is None else settings.fallback_approver
                # one of the item's own people is no stand-in where an item
                # that nobody can decide waits: it is listed, not put to them
                if waits and no_manager is not None and stand_in in items_own:
                    stand_in = None
                if stand_in is not None:
                    assignees.append(
                        {"kind": str(WhoKind.PERSON), "ref": str(stand_in)}
                    )
            else:
                assignees.append({"kind": str(who.kind), "ref": who.ref})
        if waits and not skipped and not assignees:
            why = unfilled.get(position) or no_manager or "nobody is named"
            unfilled[position] = why.replace(str(subject_person), "the submitter")
        elif not skipped and not assignees:
            raise RunRefused(
                f"step {step.label!r} is the manager's and {no_manager}; record "
                "another manager, or set the approver to use when there is none"
            )
        if (
            no_manager is not None
            and len(assignees) == 1
            and assignees[0]["ref"] == str(settings.fallback_approver)
        ):
            try:
                _check_fallback(
                    db,
                    tenant_id,
                    declaration,
                    settings,
                    step.kind,
                    stored_facts,
                    items_own,
                    placed,
                    no_manager,
                    people,
                )
            except RunRefused as refused:
                if not waits:
                    raise
                assignees = []
                unfilled[position] = str(refused).replace(
                    str(subject_person), "the submitter"
                )
        if step.kind is StepKind.APPROVAL and not skipped:
            placed.update(
                UUID(a["ref"]) for a in assignees if a["kind"] == WhoKind.PERSON
            )
        plan.append(assignees)

    if stored.version is None:  # only published rows reach here
        raise RunRefused(f"{declaration.code} has no published definition")
    run = ProcessRun(
        tenant_id=tenant_id,
        process_code=declaration.code,
        definition_id=stored.id,
        definition_version=stored.version,
        subject_type=declaration.subject_type,
        subject_id=subject_id,
        content_digest=content_digest,
        command=command,
        submitted_by=submitted_by,
        own_people=sorted(str(p) for p in {submitted_by, *own_people.values()}),
        approval_required=settings.approval_required,
        allow_own_approval=settings.allow_own_approval,
        allow_repeat_approver=settings.allow_repeat_approver,
        facts={code: stored_value(value) for code, value in facts.items()},
        state=RunState.OPEN,
        basis=Basis.ALREADY_APPROVED if covered else None,
        title=title[:200] if title else None,
        idempotency_key=idempotency_key,
    )
    try:
        with conflict_savepoint(db):
            db.add(run)
            db.flush()
    except IntegrityError as error:
        raise RunRefused(
            "this item has an open run or an unused approval (cancel it first), or "
            "the key was used concurrently"
        ) from error

    steps: list[ProcessRunStep] = []
    for position, step in enumerate(chosen, start=1):
        assignees = plan[position - 1]
        skipped = step.kind is StepKind.APPROVAL and not needs_approval
        row = ProcessRunStep(
            tenant_id=tenant_id,
            run_id=run.id,
            position=position,
            kind=str(step.kind),
            label=step.label,
            assignees=assignees,
            how_many=step.how_many,
            due_in_days=step.due_in_days,
            state=StepState.SKIPPED if skipped else StepState.WAITING,
            note=unfilled.get(position),
        )
        db.add(row)
        steps.append(row)
    db.flush()
    _advance(db, run, steps)
    _audit(
        db,
        tenant_id,
        submitted_by,
        "approvals.run_started",
        "approvals.process_run",
        str(run.id),
        {
            "process": declaration.code,
            "subject_id": subject_id,
            "definition_version": stored.version,
            "approval_required": settings.approval_required,
            "basis": run.basis,
        },
    )
    # a manager step: whoever keeps the line may have something to tell of it
    for source in line_manager_sources():
        for upto in reached:
            source.passed(db, tenant_id, subject_person, upto)
    return _view(db, run)


def record_vote(
    db: Session,
    *,
    tenant_id: UUID,
    declaration: ProcessDeclaration,
    subject_id: str,
    shown: Shown,
    actor_id: UUID,
    vote: DecisionAction,
    people: People,
    reason: str | None = None,
    on_behalf_of: UUID | None = None,
    lowered_to: Money | None = None,
) -> RunView:
    """Approve, reject or send back the current approval step.

    This records the vote only. Whoever shows items to people calls the module
    that owns the item, which votes here and then acts, one item per
    transaction.

    `lowered_to` is what this approval allows where the approver lowered the
    item: the approver's limit is held against it. Who is asked to approve was
    decided on what was claimed, and stays.

    `subject_id` is the item the caller is acting on and `shown` what the person
    was looking at. Anything else than that item's open run with that content is
    refused.
    """
    try:
        vote = DecisionAction(vote)  # plain text must not slip past `is`
    except ValueError as error:
        raise ApprovalError(f"{vote!r} is not a decision") from error
    run = _shown_run(db, tenant_id, subject_id, shown)
    _check_declaration(run, declaration)
    steps = _steps(db, run)
    step = _current(steps)
    if step.kind != StepKind.APPROVAL:
        raise RunRefused("the current step is a task, not an approval")
    request = _request(db, run, step)

    own = _own(run)
    principal = on_behalf_of or actor_id
    if principal != actor_id:
        if not delegation_is_recorded(
            db, tenant_id=tenant_id, from_person=principal, to_person=actor_id
        ):
            raise DelegationRefused(f"no active delegation from {principal}")
        if actor_id in own:
            raise DelegationRefused(
                "one's own item is not decided with another's right"
            )
    if principal not in _members(step.assignees, people) or not people.holds(
        principal, declaration.act_permission
    ):
        raise NotEligible(f"{principal} cannot decide step {step.label!r}")

    # With own approval off, one's own item cannot be decided either way:
    # the same rule `waiting_for` lists by.
    theirs = bool({actor_id, principal} & set(own))
    if theirs and not run.allow_own_approval:
        raise SelfApprovalRefused("own approval is off for this process")
    is_own = vote is DecisionAction.APPROVE and theirs
    needs_reason = is_own or vote is not DecisionAction.APPROVE
    if needs_reason and not (reason or "").strip():
        raise ReasonRequired("own approval, rejection and send back need a reason")

    if {actor_id, principal} & _spent(db, run, step):
        raise DuplicateDecision(
            "this person already decided this step"
            if run.allow_repeat_approver
            else "this process needs a different person on every step"
        )

    if vote is DecisionAction.APPROVE:
        # Locked until commit: a second vote waits and then counts this one.
        refusal = authority_refusal(
            db,
            tenant_id=tenant_id,
            declaration=declaration,
            facts=run.facts,
            person_id=principal,
            people=people,
            run_id=run.id,
            lock=True,
            amount=lowered_to,
        )
        if refusal:
            raise OverAuthorityLimit(refusal)

    delegated_from = principal if principal != actor_id else None
    db.add(
        ApprovalDecision(
            tenant_id=tenant_id,
            request_id=request.id,
            level=step.position,
            actor_id=actor_id,
            action=str(vote),
            comment=reason,
            delegated_from=delegated_from,
            own_approval=is_own,
            mfa_verified=False,
            decided_at=_now(),
        )
    )
    db.flush()
    details: dict[str, object] = {
        "position": step.position,
        "vote": str(vote),
        "on_behalf_of": str(delegated_from) if delegated_from else None,
        "reason": reason,
    }
    for action in ("approvals.vote_recorded",) + (
        ("approvals.own_approval",) if is_own else ()
    ):
        _audit(
            db,
            tenant_id,
            actor_id,
            action,
            "approvals.process_run",
            str(run.id),
            details,
        )

    if vote is DecisionAction.APPROVE:
        approvers = {
            v.actor_id
            for v in _votes(db, run, step)
            if v.action == str(DecisionAction.APPROVE)
        }
        if len(approvers) >= step.how_many:
            request.state = str(ApprovalState.APPROVED)
            request.completed_at = database_now(db)
            step.state = StepState.DONE
            step.completed_by = actor_id
            step.completed_at = _now()
            db.flush()
            _advance(db, run, steps)
    else:
        request.state = str(ApprovalState.REJECTED)
        request.completed_at = database_now(db)
        request.note = reason
        step.state = StepState.DONE
        step.completed_by = actor_id
        step.completed_at = _now()
        step.note = reason
        run.state = (
            RunState.REJECTED if vote is DecisionAction.REJECT else RunState.SENT_BACK
        )
        run.outcome_reason = reason
        run.completed_at = _now()
        db.flush()
    return _view(db, run)


def complete_task(
    db: Session,
    *,
    tenant_id: UUID,
    subject_id: str,
    shown: Shown,
    position: int,
    completed_by: UUID,
    people: People,
    note: str | None = None,
) -> RunView:
    run = _shown_run(db, tenant_id, subject_id, shown)
    steps = _steps(db, run)
    step = _current(steps)
    if step.position != position or step.kind != StepKind.TASK:
        raise RunRefused(f"step {position} is not an open task")
    if completed_by not in _members(step.assignees, people):
        raise NotEligible(f"{completed_by} is not assigned to {step.label!r}")
    step.state = StepState.DONE
    step.completed_by = completed_by
    step.completed_at = _now()
    step.note = note
    db.flush()
    _advance(db, run, steps)
    _audit(
        db,
        tenant_id,
        completed_by,
        "approvals.task_completed",
        "approvals.process_run",
        str(run.id),
        {"position": position},
    )
    return _view(db, run)


def _cancel(
    db: Session, run: ProcessRun, cancelled_by: UUID | None, reason: str
) -> RunView:
    if not reason.strip():
        raise ReasonRequired("cancelling needs a reason")
    for step in _steps(db, run):
        if step.state == StepState.OPEN and step.request_id is not None:
            request = _request(db, run, step)
            request.state = str(ApprovalState.CANCELLED)
            request.completed_at = database_now(db)
            request.note = reason
    run.state = RunState.CANCELLED
    run.outcome_reason = reason
    run.completed_at = _now()
    db.flush()
    _audit(
        db,
        run.tenant_id,
        cancelled_by,
        "approvals.run_cancelled",
        "approvals.process_run",
        str(run.id),
        {"reason": reason},
    )
    return _view(db, run)


def end_round(db: Session, *, tenant_id: UUID, run_id: UUID, reason: str) -> None:
    """End an open round whose record left it (`rounds`); no person ends it."""
    run = _lock_run(db, tenant_id, run_id)
    if run.state == RunState.OPEN:
        _cancel(db, run, None, reason)


def cancel_run(
    db: Session, *, tenant_id: UUID, run_id: UUID, cancelled_by: UUID, reason: str
) -> RunView:
    """The submitter withdraws their own open item, or an approval not yet used."""
    run = _cancellable_run(db, tenant_id, run_id)
    if run.submitted_by != cancelled_by:
        raise NotRequester("only the submitter may cancel this run")
    return _cancel(db, run, cancelled_by, reason)


def expire_run(db: Session, *, tenant_id: UUID, run_id: UUID, reason: str) -> RunView:
    """A job ends an approval that waited too long. Only an open one: a finished
    one is a decision somebody made, and is not undone by time. No person ends
    it, and none is said to have."""
    if running_job() is None:
        raise RunRefused("only a job lets an approval expire")
    run = _cancellable_run(db, tenant_id, run_id)
    if run.state != RunState.OPEN:
        raise RunRefused(f"run {run_id} is {run.state}, not open")
    return _cancel(db, run, None, reason)


def cancel_for_ended_subject(
    db: Session, *, tenant_id: UUID, run_id: UUID, ended_by: UUID, reason: str
) -> RunView:
    """End an open or unused item whose subject its owner just ended (a draft
    withdrawn): there is nothing left to decide. For the owning module, inside
    the save that ends the subject and under its own right; whoever asked, the
    one who ended it is recorded."""
    return _cancel(db, _cancellable_run(db, tenant_id, run_id), ended_by, reason)


def manage_cancel_run(
    db: Session,
    *,
    tenant_id: UUID,
    run_id: UUID,
    cancelled_by: UUID,
    reason: str,
    people: People,
) -> RunView:
    _require(people, cancelled_by, MANAGE_RUNS_PERMISSION)
    run = _cancellable_run(db, tenant_id, run_id)
    return _cancel(db, run, cancelled_by, reason)


def reassign_step(
    db: Session,
    *,
    tenant_id: UUID,
    declaration: ProcessDeclaration,
    run_id: UUID,
    position: int,
    assignees: tuple[Who, ...],
    reassigned_by: UUID,
    reason: str,
    people: People,
) -> RunView:
    """Replace who may act on a current or later step. Votes already cast stay."""
    _require(people, reassigned_by, MANAGE_RUNS_PERMISSION)
    if not reason.strip():
        raise ReasonRequired("reassigning needs a reason")
    run = _open_run(db, tenant_id, run_id)
    _check_declaration(run, declaration)
    step = next(
        (
            s
            for s in _steps(db, run)
            if s.position == position and s.state in (StepState.OPEN, StepState.WAITING)
        ),
        None,
    )
    if step is None:
        raise RunRefused(f"step {position} cannot be reassigned")
    for who in assignees:
        if who.kind in (*_MANAGERS, WhoKind.CHOSEN):
            raise InvalidDefinition("reassign to a person or a role")
        named_people(who, people)
    old = list(step.assignees)
    new = [{"kind": str(w.kind), "ref": w.ref} for w in assignees]
    if _reachable(db, run, step, new, declaration, people)[0] < step.how_many:
        raise RunRefused("too few of those people can act on this step")
    step.assignees = new
    if step.kind == StepKind.APPROVAL:
        step.note = None  # why nobody could, which no longer holds
    db.flush()
    _audit(
        db,
        tenant_id,
        reassigned_by,
        "approvals.step_reassigned",
        "approvals.process_run",
        str(run.id),
        {"position": position, "old": old, "new": step.assignees, "reason": reason},
    )
    return _view(db, run)


def take_clearance(
    db: Session,
    *,
    tenant_id: UUID,
    declaration: ProcessDeclaration,
    run_id: UUID,
    subject_id: str,
    content_digest: str,
    command: str,
    acted_by: UUID | None,
    act_key: str,
) -> Clearance:
    """Lock the run, check it covers exactly this act, and mark it acted.

    Call the owner's command next, in the SAME transaction: if the command
    refuses, roll back and the approval stands, not yet acted. A retry with the
    same key returns `already_acted`; a second key is refused. Who may act is the
    owner's own permission.

    "Once" is per run, not per item: after an act, a new run of the same item
    may be started and cleared. The owner's own state check must refuse to do
    the act a second time. Until it is used, an approval blocks a new run for
    the item and can be cancelled.
    """
    run = _lock_run(db, tenant_id, run_id)
    _check_declaration(run, declaration)
    if run.state != RunState.COMPLETED or run.basis is None:
        raise RunRefused(f"run {run_id} is {run.state}, not completed")
    if (run.subject_id, run.content_digest, run.command) != (
        subject_id,
        content_digest,
        command,
    ):
        raise ContentChanged("the run does not cover this item, content and command")
    already = run.acted_at is not None
    if already and run.act_key != act_key:
        raise RunRefused(f"run {run_id} was already acted on")
    if not already:
        run.acted_at = _now()
        run.acted_by = acted_by
        run.act_key = act_key
        db.flush()
        _audit(
            db,
            tenant_id,
            acted_by,
            "approvals.action_taken",
            "approvals.process_run",
            str(run.id),
            {"command": command, "basis": run.basis},
        )
    return Clearance(
        run_id=run.id,
        command=command,
        subject_id=subject_id,
        content_digest=content_digest,
        basis=Basis(run.basis),
        definition_version=run.definition_version,
        already_acted=already,
    )


def hold_for_command(db: Session, tenant_id: UUID, run_id: UUID) -> None:
    """Only the run's lock, before the command locks its record."""
    _lock_run(db, tenant_id, run_id)


def clear_for_command(
    db: Session,
    *,
    tenant_id: UUID,
    run_id: UUID,
    command: str,
    subject_id: str,
    content_digest: str,
    refused: str,
    acted_by: UUID | None,
    act_key: str,
) -> None:
    """The ground ``approvals.clearance``: the run decided this record, this
    command and this content, and is used here once. ``refused``: the command
    records a refusal, so the run ended that way ("rejected" or "sent_back")."""
    run = _lock_run(db, tenant_id, run_id)
    found = registered_processes().get(run.process_code)
    if found is None:
        raise RunRefused(f"run {run_id} belongs to no process of this application")
    if not refused:
        take_clearance(
            db,
            tenant_id=tenant_id,
            declaration=found.declaration,
            run_id=run_id,
            subject_id=subject_id,
            content_digest=content_digest,
            command=command,
            acted_by=acted_by,
            act_key=act_key,
        )
        return
    if run.state != refused:
        raise RunRefused(f"run {run_id} is {run.state}, not {refused}")
    if (run.subject_id, run.content_digest, run.command) != (
        subject_id,
        content_digest,
        command,
    ):
        raise ContentChanged("the run does not cover this item, content and command")
    if run.acted_at is not None:
        if run.act_key != act_key:
            raise RunRefused(f"run {run_id} was already acted on")
        return
    run.acted_at, run.acted_by, run.act_key = _now(), acted_by, act_key
    db.flush()
    _audit(
        db,
        tenant_id,
        acted_by,
        "approvals.action_taken",
        "approvals.process_run",
        str(run.id),
        {"command": command, "refused": True},
    )


# ── Lists ───────────────────────────────────────────────────────────────────


def _open_steps(
    db: Session, tenant_id: UUID, codes: list[str]
) -> list[tuple[ProcessRun, ProcessRunStep]]:
    rows = db.execute(
        select(ProcessRun, ProcessRunStep)
        .join(
            ProcessRunStep,
            (ProcessRunStep.tenant_id == ProcessRun.tenant_id)
            & (ProcessRunStep.run_id == ProcessRun.id),
        )
        .where(
            ProcessRun.tenant_id == tenant_id,
            ProcessRun.state == RunState.OPEN,
            ProcessRun.process_code.in_(codes),
            ProcessRunStep.state == StepState.OPEN,
        )
        .order_by(ProcessRun.created_at, ProcessRun.id)
    ).all()
    return [(row[0], row[1]) for row in rows]


@dataclass(frozen=True, slots=True)
class Waited:
    """An open step, since when it waits and who is to be told of it: those who
    could act, or whoever stands in for one of them today."""

    run: ProcessRun
    step: ProcessRunStep
    since: datetime
    people: tuple[UUID, ...]
    #: Those who named stand-ins of whom none can act today.
    unstood: tuple[UUID, ...] = ()


def _can_stand(db: Session, tenant_id: UUID, person: UUID, people: People) -> bool:
    """Whether a stand-in can act today: switched on, under no hold, and neither
    gone nor away by the employment records, where those are kept."""
    # Imported here: a platform-only assembly imports this package without them.
    from dotmac_kernel import access_holds
    from dotmac_kernel.display import company_day
    from dotmac_kernel.employment import employment_road

    if not people.person_exists(person):
        return False
    if access_holds.current(db, tenant_id, person) is not None:
        return False
    road = employment_road()
    if road is None:
        return True
    day = company_day(db, tenant_id, datetime.now(UTC))
    for gone in (road.left, road.away):
        if gone is None:
            continue
        found = gone(db, tenant_id, day).subquery()
        column = next(iter(found.c))
        if db.scalar(select(column).where(column == person).limit(1)) is not None:
            return False
    return True


def _asked_now(
    db: Session,
    run: ProcessRun,
    step: ProcessRunStep,
    declaration: ProcessDeclaration,
    people: People,
    unstood: set[UUID] | None = None,
) -> set[UUID]:
    """Whom an open step asks: who could act, or whoever stands in today. A
    stand-in who cannot act counts for nothing: with none left the person is
    asked, and put into ``unstood``."""
    able = _able(run, step.kind, step.assignees, declaration, people)
    if step.kind != StepKind.APPROVAL:
        return set(able)
    told: set[UUID] = set()
    voted = _spent(db, run, step)
    for person in able - voted:
        if authority_refusal(
            db,
            tenant_id=run.tenant_id,
            declaration=declaration,
            facts=run.facts,
            person_id=person,
            people=people,
            run_id=run.id,
        ):
            continue
        # A stand-in never decides what is their own.
        named = [
            one
            for one in stand_ins(db, tenant_id=run.tenant_id, from_person=person)
            if one not in voted and one not in _own(run) and people.person_exists(one)
        ]
        standing = [one for one in named if _can_stand(db, run.tenant_id, one, people)]
        if unstood is not None and named and not standing and person not in _own(run):
            unstood.add(person)
        told.update(standing if person not in _own(run) else ())
        if not standing or person in _own(run):
            told.add(person)
    return told


def decides_now(
    db: Session,
    run: ProcessRun,
    declaration: ProcessDeclaration,
    people: People,
    person: UUID,
) -> bool:
    """Whether this person is asked to decide the run at this moment. Not a
    watcher, not somebody who decided an earlier step, not an administrator
    looking."""
    if run.state != RunState.OPEN:
        return False
    return any(
        step.kind == StepKind.APPROVAL
        and person in _asked_now(db, run, step, declaration, people)
        for step in _steps(db, run)
        if step.state == StepState.OPEN
    )


def asked_of(
    db: Session, run: ProcessRun, declaration: ProcessDeclaration, people: People
) -> tuple[UUID, ...]:
    """Who had to decide a run that was withdrawn: those its open step asked."""
    told: set[UUID] = set()
    for step in _steps(db, run):
        if step.state == StepState.OPEN:
            told |= _asked_now(db, run, step, declaration, people)
    return tuple(sorted(told, key=str))


def waited_steps(
    db: Session,
    *,
    tenant_id: UUID,
    declarations: Mapping[str, ProcessDeclaration],
    people: People,
) -> tuple[Waited, ...]:
    out: list[Waited] = []
    for run, step in _open_steps(db, tenant_id, list(declarations)):
        declaration = declarations[run.process_code]
        unstood: set[UUID] = set()
        told = _asked_now(db, run, step, declaration, people, unstood)
        if not told:
            continue
        done = [s.completed_at for s in _steps(db, run) if s.completed_at is not None]
        since = max(done) if done else run.created_at
        if since.tzinfo is None:  # SQLite returns UTC without saying so
            since = since.replace(tzinfo=UTC)
        out.append(
            Waited(
                run,
                step,
                since,
                tuple(sorted(told, key=str)),
                tuple(sorted(unstood, key=str)),
            )
        )
    return tuple(out)


def waiting_for(
    db: Session,
    *,
    tenant_id: UUID,
    person_id: UUID,
    declarations: Mapping[str, ProcessDeclaration],
    people: People,
) -> tuple[WaitingItem, ...]:
    """What this person could act on now, by the rules the commands apply.

    Includes what they could do for somebody who delegated to them. Earliest
    due first; undated last.
    """
    delegators = sorted(
        active_delegators(db, tenant_id=tenant_id, to_person=person_id), key=str
    )
    zone = organisation_zone(db, tenant_id)
    today = organisation_today(db, tenant_id)
    items: list[WaitingItem] = []
    for run, step in _open_steps(db, tenant_id, list(declarations)):
        own = _own(run)
        members = _members(step.assignees, people)
        on_behalf_of: UUID | None = None
        if step.kind == StepKind.TASK:
            if person_id not in members:
                continue
        else:
            permission = declarations[run.process_code].act_permission
            voted = _spent(db, run, step)
            for principal in (person_id, *delegators):
                if principal not in members or not people.holds(principal, permission):
                    continue
                if {person_id, principal} & voted:
                    continue
                if {person_id, principal} & set(own) and not run.allow_own_approval:
                    continue
                if principal != person_id:
                    if person_id in own:  # not with another's right
                        continue
                    on_behalf_of = principal
                if authority_refusal(
                    db,
                    tenant_id=tenant_id,
                    declaration=declarations[run.process_code],
                    facts=run.facts,
                    person_id=principal,
                    people=people,
                    run_id=run.id,
                ):
                    continue
                break
            else:
                continue
        declaration = declarations[run.process_code]
        submitted_at = run.created_at
        if submitted_at.tzinfo is None:  # SQLite returns UTC without saying so
            submitted_at = submitted_at.replace(tzinfo=UTC)
        stored = run.facts.get(declaration.limited_fact or "")
        items.append(
            WaitingItem(
                run_id=run.id,
                process_code=run.process_code,
                subject_type=run.subject_type,
                subject_id=run.subject_id,
                content_digest=run.content_digest,
                position=step.position,
                kind=StepKind(step.kind),
                label=step.label,
                due_on=step.due_on,
                overdue=step.due_on is not None and step.due_on < today,
                on_behalf_of=on_behalf_of,
                own_item=step.kind == StepKind.APPROVAL and person_id in own,
                title=run.title or declaration.title or declaration.code,
                link=page_of(
                    run.subject_id,
                    kind=declaration.kind,
                    link=declaration.link or "",
                )
                or None,
                amount=None if stored is None else load_amount(stored),
                submitted_at=submitted_at,
                age_days=(today - submitted_at.astimezone(zone).date()).days,
            )
        )
    items.sort(key=lambda item: item.due_on or date.max)
    return tuple(items)


def stuck_steps(
    db: Session,
    *,
    tenant_id: UUID,
    declarations: Mapping[str, ProcessDeclaration],
    people: People,
    run_id: UUID | None = None,
) -> tuple[BlockedStep, ...]:
    """Current steps nobody (or too few) can act on. No right is asked: who is
    shown them is the caller's to decide.

    Computed from today's people, so a role gaining a member unblocks by itself.
    """
    blocked: list[BlockedStep] = []
    for run, step in _open_steps(db, tenant_id, list(declarations)):
        if run_id is not None and run.id != run_id:
            continue
        available, reason = _reachable(
            db,
            run,
            step,
            step.assignees,
            declarations[run.process_code],
            people,
        )
        if available < step.how_many:
            blocked.append(
                BlockedStep(
                    run.id,
                    step.position,
                    step.label,
                    step.how_many,
                    available,
                    reason or (step.note if step.kind == StepKind.APPROVAL else None),
                )
            )
    return tuple(blocked)


def blocked_steps(
    db: Session,
    *,
    tenant_id: UUID,
    viewed_by: UUID,
    declarations: Mapping[str, ProcessDeclaration],
    people: People,
) -> tuple[BlockedStep, ...]:
    """Current steps nobody (or too few) can act on, to be reassigned."""
    _require(people, viewed_by, MANAGE_RUNS_PERMISSION)
    return stuck_steps(
        db, tenant_id=tenant_id, declarations=declarations, people=people
    )
