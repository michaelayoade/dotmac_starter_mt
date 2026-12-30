"""The link between mailings and approvals: the process, asking for it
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
from dotmac_kernel import channels
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.semantic_encoding import digest_of, encode_fields
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_template_studio import published_text
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_campaigns import mailing_link
from dotmac_campaigns.approval import (
    APPROVAL_POINT,
    ASKED,
    CANT,
    NEEDED,
    NOT_HELD,
    OTHERS,
    words,
)
from dotmac_campaigns.models import (
    Campaign,
    CampaignRecipient,
    CampaignRevision,
    CampaignStep,
)

__all__ = ["PROCESS", "REGISTERED", "module"]

PROCESS: Final = ProcessDeclaration(
    code="campaigns.mailing",
    subject_type="campaigns.mailing",
    facts=(),
    own_people=(SUBMITTER,),
    commands=("campaigns.mailing.release",),
    act_permission="campaigns.campaign.change",
    title="Mailing",
    kind="campaign",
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


def _steps(db: Session, row: Campaign) -> list[CampaignStep]:
    revision = db.scalar(
        select(CampaignRevision.id)
        .where(
            CampaignRevision.tenant_id == row.tenant_id,
            CampaignRevision.campaign_id == row.id,
        )
        .order_by(CampaignRevision.revision_number.desc())
        .limit(1)
    )
    return list(
        db.scalars(
            select(CampaignStep)
            .where(
                CampaignStep.tenant_id == row.tenant_id,
                CampaignStep.revision_id == revision,
            )
            .order_by(CampaignStep.position)
        )
    )


def _people(db: Session, row: Campaign) -> list[str]:
    return sorted(
        str(one)
        for one in db.scalars(
            select(CampaignRecipient.id).where(
                CampaignRecipient.tenant_id == row.tenant_id,
                CampaignRecipient.campaign_id == row.id,
            )
        )
    )


def _content(db: Session, row: Campaign) -> list[tuple[str, object]]:
    """What is approved: the name, the templates, the people and how it repeats.
    Not the time it is sent."""
    return [
        ("id", str(row.id)),
        ("name", row.name),
        ("connection", str(row.connection_id or "")),
        ("message", _message(db, row)),
        ("repeat", f"{row.repeat_every or ''}:{row.repeat_until or ''}"),
        ("date", row.date_code or ""),
        *([("page", row.link_page)] if row.link_page else []),
        (
            "steps",
            "|".join(
                f"{one.template_channel}:{one.template_slug}:"
                f"{words(db, row.tenant_id, one)}:{one.delay_seconds}"
                for one in _steps(db, row)
            ),
        ),
        ("people", "|".join(_people(db, row))),
    ]


def _message(db: Session, row: Campaign) -> str:
    """Kind (marketing or service), channel and sender of the latest revision."""
    found = db.execute(
        select(
            CampaignRevision.kind,
            CampaignRevision.channel,
            CampaignRevision.sender_key,
        )
        .where(
            CampaignRevision.tenant_id == row.tenant_id,
            CampaignRevision.campaign_id == row.id,
        )
        .order_by(CampaignRevision.revision_number.desc())
        .limit(1)
    ).first()
    return ":".join(str(one or "") for one in found or ())


def _digest(db: Session, row: Campaign) -> str:
    content = encode_fields(_content(db, row))
    return f"sha256:{digest_of('campaigns.mailing.v2', content)[-64:]}"


def _row(db: Session, tenant_id: UUID, record_id: UUID) -> Campaign:
    row = db.get(Campaign, record_id)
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
            idempotency_key=f"campaigns.mailing:{row.id}:{before or 'first'}:{digest}",
            people=KernelPeople(ctx.db, ctx.tenant_id),
            title=row.name,
        )
    except ApprovalError:
        raise ActionRefused(CANT) from None
    row.approval_run_id = run.id
    ctx.db.flush()


def _clear(db: Session, row: Campaign, actor: UUID | None) -> T | None:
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
            act_key=f"campaigns.mailing:{row.id}:{run_id}",
        )
    except ApprovalError:
        return NOT_HELD
    for one in _steps(db, row):
        one.approved_words = words(db, row.tenant_id, one)
    # a repeat approved for new words: the later repeats have them from the first
    if row.repeated_from and (first := db.get(Campaign, row.repeated_from)):
        new = {one.position: one.approved_words for one in _steps(db, row)}
        for one in _steps(db, first):
            one.approved_words = new.get(one.position, one.approved_words)
    db.flush()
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
    row = db.get(Campaign, UUID(subject_id))
    if row is None or row.tenant_id != tenant_id:
        return ()
    shown = [("Mailing", row.name)]
    if row.repeat_every:
        who = (
            "those whose date falls then"
            if row.repeat_every == "date"
            else "everybody who has said yes by then"
        )
        shown.append(("Covers", f"Every repeat with these words, to {who}"))
    sent_by = _message(db, row).split(":")
    if row.connection_id is not None:
        sent_by[-1] = channels.chosen(db, tenant_id, [row.connection_id])[0].name
    shown.append(("Kind, channel and sender", ", ".join(filter(None, sent_by))))
    for one in _steps(db, row):
        text = ""
        if one.template_slug:
            text = published_text(
                db, tenant_id, one.template_slug, one.template_channel
            )
        days = one.delay_seconds // 86400
        after = f", {days} days after the one before" if one.position else ""
        shown.append(
            (
                f"Message {one.position + 1}{after}: {one.template_slug}",
                text or "Nothing published",
            )
        )
    if said := mailing_link.remark(db, row):
        shown.append(("Link", said))
    shown.append(("People chosen", str(len(_people(db, row)))))
    return tuple(shown)


def _stands(db: Session, tenant_id: UUID, subject_id: str, run_id: UUID) -> str | None:
    row = db.get(Campaign, UUID(subject_id))
    if row is None or row.tenant_id != tenant_id or row.approval_run_id != run_id:
        return None
    if row.status in ("cancelled", "completed"):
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
    watched=(
        (Campaign, "id"),
        (CampaignRevision, "campaign_id"),
        (CampaignRecipient, "campaign_id"),
    ),
    ends_on_change=True,
)

module = ModuleManifest(
    code="campaigns_approvals",
    version="0.1.0",
    joins=("campaigns", "approvals"),
    effects=("none",),
    contributions=(
        Contribution(PROCESS_POINT, REGISTERED),
        Contribution(
            APPROVAL_POINT,
            Partner("campaigns_approvals", SimpleNamespace(ask=_ask, clear=_clear)),
        ),
    ),
)
