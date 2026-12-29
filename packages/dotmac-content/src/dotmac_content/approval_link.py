"""The link between posts and approvals: the process, asking for it
and using it. Composed only when both modules are there; it holds no tables."""

from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

from dotmac_approvals import (
    PROCESS_POINT,
    SUBMITTER,
    ApprovalError,
    Ballot,
    DecisionAction,
    Definition,
    KernelPeople,
    People,
    ProcessDeclaration,
    RegisteredProcess,
    RunState,
    Step,
    StepKind,
    Who,
    WhoKind,
    cancel_run,
    get_run,
    record_vote,
    start_run,
    take_clearance,
)
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.semantic_encoding import digest_of, encode_fields
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_content.approval import (
    APPROVAL_POINT,
    ASKED,
    CANT,
    NEEDED,
    NOT_HELD,
    OTHERS,
)
from dotmac_content.models import ContentItem, ContentVariant

__all__ = ["PROCESS", "REGISTERED", "module"]

PROCESS: Final = ProcessDeclaration(
    code="content.post",
    subject_type="content.post",
    facts=(),
    own_people=(SUBMITTER,),
    commands=("content.post.release",),
    act_permission="content.post.change",
    title="Post",
    kind="post",
    default_definition=Definition(
        otherwise=(
            Step(
                StepKind.APPROVAL,
                "Commercial manager",
                (Who(WhoKind.ROLE, "commercial_manager"),),
            ),
        )
    ),
)


def _texts(db: Session, row: ContentItem) -> list[ContentVariant]:
    return list(
        db.scalars(
            select(ContentVariant)
            .where(
                ContentVariant.tenant_id == row.tenant_id,
                ContentVariant.content_item_id == row.id,
            )
            .order_by(ContentVariant.variant_key)
        )
    )


def _content(db: Session, row: ContentItem) -> list[tuple[str, object]]:
    """What is approved: the words, the channels' own words, the day and the
    campaign."""
    return [
        ("id", str(row.id)),
        ("title", row.title),
        ("body", row.body),
        ("planned", row.planned_for.isoformat() if row.planned_for else ""),
        ("campaign", str(row.campaign_id or "")),
        (
            "texts",
            "\x1e".join(
                f"{one.variant_key}\x1f{one.title_override or ''}\x1f"
                f"{one.body_override or ''}"
                for one in _texts(db, row)
            ),
        ),
    ]


def _digest(db: Session, row: ContentItem) -> str:
    content = encode_fields(_content(db, row))
    return f"sha256:{digest_of('content.post.v1', content)[-64:]}"


def _row(db: Session, tenant_id: UUID, record_id: UUID) -> ContentItem:
    row = db.get(ContentItem, record_id)
    if row is None or row.tenant_id != tenant_id:
        raise ActionRefused(NOT_HELD)
    return row


def _ask(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Put it forward as it is now."""
    row = _row(ctx.db, ctx.tenant_id, record_id)
    digest = _digest(ctx.db, row)
    before = row.approval_run_id
    if before is not None:
        run = get_run(ctx.db, tenant_id=ctx.tenant_id, run_id=before)
        standing = run.state == RunState.OPEN or (
            run.state == RunState.COMPLETED and run.acted_at is None
        )
        if standing and run.content_digest == digest:
            raise ActionRefused(ASKED)
        if standing:
            if run.submitted_by != ctx.actor.id:
                raise ActionRefused(OTHERS)
            cancel_run(
                ctx.db,
                tenant_id=ctx.tenant_id,
                run_id=before,
                cancelled_by=ctx.actor.id,
                reason="It was changed",
            )
    try:
        run = start_run(
            ctx.db,
            tenant_id=ctx.tenant_id,
            declaration=PROCESS,
            subject_id=str(row.id),
            content_digest=digest,
            command=PROCESS.commands[0],
            submitted_by=ctx.actor.id,
            own_people={},
            facts={},
            idempotency_key=f"content.post:{row.id}:{before or 'first'}:{digest}",
            people=KernelPeople(ctx.db, ctx.tenant_id),
            title=row.title,
        )
    except ApprovalError:
        raise ActionRefused(CANT) from None
    row.approval_run_id = run.id
    ctx.db.flush()


def _clear(db: Session, row: ContentItem, actor: UUID | None) -> T | None:
    """Use the approval for what is about to happen, in the same save. The
    words of the refusal, or none: it was just used."""
    run_id = row.approval_run_id
    if run_id is None:
        return NEEDED
    try:
        take_clearance(
            db,
            tenant_id=row.tenant_id,
            declaration=PROCESS,
            run_id=run_id,
            subject_id=str(row.id),
            content_digest=_digest(db, row),
            command=PROCESS.commands[0],
            acted_by=actor,
            act_key=f"content.post:{row.id}:{run_id}",
        )
    except ApprovalError:
        return NOT_HELD
    return None


def _decide(
    db: Session, _: ProcessDeclaration, ballot: Ballot, people: People
) -> object:
    row = _row(db, ballot.tenant_id, UUID(ballot.subject_id))
    run_id = row.approval_run_id
    run = record_vote(
        db,
        tenant_id=ballot.tenant_id,
        declaration=PROCESS,
        subject_id=ballot.subject_id,
        shown=ballot.shown,
        actor_id=ballot.actor_id,
        vote=ballot.vote,
        people=people,
        reason=ballot.reason,
        on_behalf_of=ballot.on_behalf_of,
    )
    if run.id != run_id or run.content_digest != _digest(db, row):
        raise ActionRefused(NOT_HELD)
    return run


def _explain(
    db: Session, tenant_id: UUID, subject_id: str
) -> tuple[tuple[str, str], ...]:
    row = db.get(ContentItem, UUID(subject_id))
    if row is None or row.tenant_id != tenant_id:
        return ()
    said = [("Post", row.title), ("Text", row.body)]
    said += [
        (one.variant_key, one.body_override or one.title_override or "")
        for one in _texts(db, row)
    ]
    return tuple(said)


def _stands(db: Session, tenant_id: UUID, subject_id: str, run_id: UUID) -> str | None:
    row = db.get(ContentItem, UUID(subject_id))
    if row is None or row.tenant_id != tenant_id or row.approval_run_id != run_id:
        return None
    if row.state != "draft":
        return None
    return _digest(db, row)


REGISTERED: Final = RegisteredProcess(
    PROCESS.code,
    PROCESS,
    _decide,
    explain=_explain,
    # the run ends sent back; putting it forward again starts a new one
    votes=tuple(DecisionAction),
    send_back=_decide,
    stands=_stands,
    watched=((ContentItem, "id"), (ContentVariant, "content_item_id")),
    ends_on_change=True,
)

module = ModuleManifest(
    code="content_approvals",
    version="0.1.0",
    joins=("content", "approvals"),
    effects=("none",),
    contributions=(
        Contribution(PROCESS_POINT, REGISTERED),
        Contribution(
            APPROVAL_POINT,
            Partner("content_approvals", SimpleNamespace(ask=_ask, clear=_clear)),
        ),
    ),
)
