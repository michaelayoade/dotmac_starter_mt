"""Who holds a conversation: this module's assignment rows, given to inbox.

A capacity set for a person is kept; presence is routing's own and is not asked
here. A team without a person is a place in the team's queue.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from functools import cache, partial
from uuid import UUID

import sqlalchemy as sa
from dotmac_inbox import (
    Status,
    bind_team_of,
    conversations_seen,
    handed_on,
    install_assignment_port,
    install_queue_place,
    install_team_names,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.models import Party, PartyRoleGrant
from dotmac_kernel.person_now import person_now
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.web_surfaces import STAFF
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_inbox_operations.contracts import (
    AdmitToQueue,
    AssignmentStatus,
    Conflict,
    QueueEntryStatus,
    ReleaseConversation,
)
from dotmac_inbox_operations.models import (
    ConversationAssignment,
    InboxAgentPresence,
    InboxQueue,
    InboxQueueEntry,
)
from dotmac_inbox_operations.service import (
    active_assignment,
    admit_to_queue,
    cancel_queue_entry,
    insert_assignment,
    release_conversation,
)

_WORK = "inbox.work"
_LOG = logging.getLogger(__name__)
_NOT_THERE = T("inbox.refused.queue", "That team or person is not there.")
_NOT_A_MEMBER = T(
    "inbox.refused.not_a_member",
    "Not in that queue. Choose a queue they are in: the conversation moves there.",
)
_FULL = T("inbox.refused.full", "They hold as many conversations as they may.")


def staff(db: Session, tenant_id: UUID) -> list[tuple[UUID, str]]:
    """Who holds ``inbox.work`` now: active, not held, asked of the kernel."""
    candidates = db.execute(
        sa.select(Party.id, Party.display_name)
        .where(
            Party.tenant_id == tenant_id,
            Party.is_active.is_(True),
            Party.id.in_(
                sa.select(PartyRoleGrant.party_id).where(
                    PartyRoleGrant.tenant_id == tenant_id
                )
            ),
        )
        .order_by(Party.display_name, Party.id)
        .limit(200)
    ).all()
    found = []
    for party_id, name in candidates:
        person = person_now(db, tenant_id, party_id, STAFF)
        if person is not None and _WORK in person.permissions:
            found.append((party_id, name))
    return found


def _full(db: Session, tenant_id: UUID, person: UUID) -> bool:
    """A person with a capacity set holds no more than it. None set: no limit."""
    capacity = db.scalar(
        sa.select(InboxAgentPresence.assignment_capacity)
        .where(
            InboxAgentPresence.tenant_id == tenant_id,
            InboxAgentPresence.agent_reference == str(person),
        )
        .with_for_update()
    )
    if capacity is None:
        return False
    held = db.scalar(
        sa.select(sa.func.count())
        .select_from(ConversationAssignment)
        .where(
            ConversationAssignment.tenant_id == tenant_id,
            ConversationAssignment.agent_reference == str(person),
            ConversationAssignment.status == AssignmentStatus.ASSIGNED,
        )
    )
    return (held or 0) >= capacity


#: Set by `members`, which knows who a queue names.
MEMBERSHIP: list[Callable[[Session, UUID, UUID, UUID], bool]] = []


#: As above, for what is already held (`members.keeps`).
KEEPING: list[Callable[[Session, UUID, UUID, UUID], bool]] = []


def _keeps(db: Session, tenant_id: UUID, queue: UUID, person: UUID) -> bool:
    return KEEPING[0](db, tenant_id, queue, person) if KEEPING else True


def _in_queue(db: Session, tenant_id: UUID, queue: UUID, person: UUID) -> bool:
    return MEMBERSHIP[0](db, tenant_id, queue, person) if MEMBERSHIP else True


class _Assignment:
    def queues(self, ctx: ListContext) -> list[tuple[str, str]]:
        rows = ctx.db.execute(
            sa.select(InboxQueue.id, InboxQueue.name)
            .where(InboxQueue.tenant_id == ctx.tenant_id, InboxQueue.active.is_(True))
            .order_by(InboxQueue.name)
        )
        return [(str(row[0]), row[1]) for row in rows]

    def people(self, ctx: ListContext) -> list[tuple[str, str]]:
        return [(str(i), name) for i, name in staff(ctx.db, ctx.tenant_id)]

    def assign(
        self, ctx: ListContext, conversation_id: UUID, queue: UUID, person: UUID
    ) -> None:
        if str(queue) not in {i for i, _ in self.queues(ctx)} or person not in {
            i for i, _ in staff(ctx.db, ctx.tenant_id)
        }:
            raise ActionRefused(_NOT_THERE)
        # only who is in the queue today holds its work (`due.hand_back`)
        if not _in_queue(ctx.db, ctx.tenant_id, queue, person):
            raise ActionRefused(_NOT_A_MEMBER)
        held = active_assignment(ctx.db, ctx.tenant_id, str(conversation_id), lock=True)
        if held is not None:
            if held.queue_id == queue and held.agent_reference == str(person):
                return
        if _full(ctx.db, ctx.tenant_id, person):
            raise ActionRefused(_FULL)
        if held is not None:
            self._end(ctx, held, "reassigned")
        self._leave_queue(ctx, conversation_id)
        insert_assignment(
            ctx.db,
            tenant_id=ctx.tenant_id,
            conversation_reference=str(conversation_id),
            queue_id=queue,
            agent_reference=str(person),
            assigned_at=ctx.now,
            reason="assigned",
            actor_reference=str(ctx.actor.id),
        )

    def to_team(self, ctx: ListContext, conversation_id: UUID, queue: UUID) -> None:
        """Waiting in a team's queue, with no person."""
        if str(queue) not in {i for i, _ in self.queues(ctx)}:
            raise ActionRefused(_NOT_THERE)
        self.release(ctx, conversation_id)
        self._leave_queue(ctx, conversation_id)
        admit_to_queue(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=AdmitToQueue(queue, str(conversation_id)),
        )

    def _leave_queue(self, ctx: ListContext, conversation_id: UUID) -> None:
        waiting = ctx.db.scalar(
            sa.select(InboxQueueEntry.id).where(
                InboxQueueEntry.tenant_id == ctx.tenant_id,
                InboxQueueEntry.conversation_reference == str(conversation_id),
                InboxQueueEntry.status == QueueEntryStatus.QUEUED,
            )
        )
        if waiting is not None:
            cancel_queue_entry(
                ctx.db, scope=TenantScope(ctx.tenant_id), entry_id=waiting
            )

    def release(self, ctx: ListContext, conversation_id: UUID) -> None:
        held = active_assignment(ctx.db, ctx.tenant_id, str(conversation_id), lock=True)
        if held is not None:
            self._end(ctx, held, "released")

    def _end(self, ctx: ListContext, held: ConversationAssignment, reason: str) -> None:
        handed_on(
            ctx.db,
            ctx.tenant_id,
            UUID(held.conversation_reference),
            UUID(held.agent_reference),
            ctx.now,
        )
        release_conversation(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=ReleaseConversation(held.id, ctx.now, reason, str(ctx.actor.id)),
        )

    def closing(
        self, db: Session, tenant_id: UUID, conversation_id: UUID
    ) -> tuple[list[str], bool, bool]:
        """What its team asks at closing: outcomes to choose from, whether a
        label, whether a ticket or lead."""
        queue_id = _team(db, tenant_id, conversation_id)
        queue = None if queue_id is None else db.get(InboxQueue, queue_id)
        if queue is None or queue.tenant_id != tenant_id:
            return [], False, False
        return (
            _words(queue.closing_outcomes),
            queue.closing_tag,
            queue.closing_record,
        )

    def places(
        self, db: Session, scope: TenantScope, ids: Sequence[UUID]
    ) -> Mapping[UUID, int]:
        return places(db, scope.tenant_id, ids)

    def holders(
        self, db: Session, scope: TenantScope, ids: Sequence[UUID]
    ) -> Mapping[UUID, str]:
        held = db.execute(
            sa.select(
                ConversationAssignment.conversation_reference,
                ConversationAssignment.agent_reference,
                ConversationAssignment.queue_id,
            ).where(
                ConversationAssignment.tenant_id == scope.tenant_id,
                ConversationAssignment.status == AssignmentStatus.ASSIGNED,
                ConversationAssignment.conversation_reference.in_(
                    [str(i) for i in ids]
                ),
            )
        ).all()
        keeps = cache(partial(_keeps, db, scope.tenant_id))
        # who is in the queue today; one who left is shown the queue instead
        rows = [
            (ref, agent)
            for ref, agent, queue in held
            if queue is None or keeps(queue, UUID(agent))
        ]
        gone_from = {
            ref: queue for ref, agent, queue in held if (ref, agent) not in rows
        }
        names = {
            str(i): name
            for i, name in db.execute(
                sa.select(Party.id, Party.display_name).where(
                    Party.tenant_id == scope.tenant_id,
                    Party.id.in_([UUID(agent) for _, agent in rows]),
                )
            )
        }
        waiting = db.execute(
            sa.select(InboxQueueEntry.conversation_reference, InboxQueue.name)
            .join(
                InboxQueue,
                sa.and_(
                    InboxQueue.tenant_id == InboxQueueEntry.tenant_id,
                    InboxQueue.id == InboxQueueEntry.queue_id,
                ),
            )
            .where(
                InboxQueueEntry.tenant_id == scope.tenant_id,
                InboxQueueEntry.status == QueueEntryStatus.QUEUED,
                InboxQueueEntry.conversation_reference.in_([str(i) for i in ids]),
            )
        )
        out = {UUID(ref): name for ref, name in waiting}
        for ref, queue in gone_from.items():
            left = db.get(InboxQueue, queue)
            out[UUID(ref)] = left.name if left is not None else ""
        out.update({UUID(ref): names.get(agent, "") for ref, agent in rows})
        return out


def places(db: Session, tenant_id: UUID, ids: Sequence[UUID]) -> dict[UUID, int]:
    """The place in its team's queue of each conversation that waits in one: 1 is
    next. Only a place; when somebody is free is not known."""
    ahead = sa.orm.aliased(InboxQueueEntry)
    seen = conversations_seen(tenant_id).subquery()
    rows = db.execute(
        sa.select(InboxQueueEntry.conversation_reference, sa.func.count(ahead.id))
        .outerjoin(
            ahead,
            sa.and_(
                ahead.tenant_id == InboxQueueEntry.tenant_id,
                ahead.queue_id == InboxQueueEntry.queue_id,
                ahead.status == QueueEntryStatus.QUEUED,
                sa.tuple_(ahead.entered_at, ahead.queue_position)
                < sa.tuple_(InboxQueueEntry.entered_at, InboxQueueEntry.queue_position),
                # one already answered and closed is ahead of nobody
                ahead.conversation_reference.not_in(
                    sa.select(sa.cast(seen.c.id, sa.String)).where(
                        seen.c.status == Status.RESOLVED.value
                    )
                ),
            ),
        )
        .where(
            InboxQueueEntry.tenant_id == tenant_id,
            InboxQueueEntry.status == QueueEntryStatus.QUEUED,
            InboxQueueEntry.conversation_reference.in_([str(i) for i in ids]),
        )
        .group_by(InboxQueueEntry.conversation_reference)
    )
    return {UUID(reference): count + 1 for reference, count in rows}


def place(db: Session, tenant_id: UUID, conversation_id: UUID) -> int | None:
    return places(db, tenant_id, [conversation_id]).get(conversation_id)


def _team(db: Session, tenant_id: UUID, conversation_id: UUID) -> UUID | None:
    """The queue holding a conversation, or that it waits in."""
    held = active_assignment(db, tenant_id, str(conversation_id))
    queue_id = (
        held.queue_id
        if held is not None
        else db.scalar(
            sa.select(InboxQueueEntry.queue_id).where(
                InboxQueueEntry.tenant_id == tenant_id,
                InboxQueueEntry.conversation_reference == str(conversation_id),
                InboxQueueEntry.status == QueueEntryStatus.QUEUED,
            )
        )
    )
    return queue_id


def _words(said: str | None) -> list[str]:
    return [w.strip() for w in (said or "").split(",") if w.strip()]


def team_name(db: Session, tenant_id: UUID, conversation_id: UUID) -> str:
    """The team holding a conversation, or waiting for it; never a person."""
    queue_id = _team(db, tenant_id, conversation_id)
    if queue_id is None:
        return ""
    name = db.scalar(
        sa.select(InboxQueue.name).where(
            InboxQueue.tenant_id == tenant_id, InboxQueue.id == queue_id
        )
    )
    return name or ""


# Who leaves a queue keeps none of its work: what they held from it goes back
# to wait there, so no list of theirs, reminder or waiting row keeps naming
# them. Who held it stays in the assignment history.

#: ``keeps(queue, person)``: whether that person is in that queue today.
Keeps = Callable[[UUID, UUID], bool]


def held_from(db: Session, tenant_id: UUID) -> list[ConversationAssignment]:
    """Everything somebody holds from a queue."""
    return list(
        db.scalars(
            sa.select(ConversationAssignment)
            .where(
                ConversationAssignment.tenant_id == tenant_id,
                ConversationAssignment.status == AssignmentStatus.ASSIGNED,
                ConversationAssignment.queue_id.is_not(None),
            )
            .order_by(ConversationAssignment.id)
        )
    )


def give_back(
    db: Session,
    tenant_id: UUID,
    assignments: list[ConversationAssignment],
    keeps: Keeps,
    now: datetime,
) -> list[ConversationAssignment]:
    """What is held by somebody who is not in its queue goes back to wait there;
    to the common list where the queue is not in use. Each on its own: one that
    can't be done leaves the others. Answers the running ones handed back."""
    given = []
    keeps = cache(keeps)  # asked once for each queue and person
    for row in assignments:
        queue = row.queue_id
        assert queue is not None
        if keeps(queue, UUID(row.agent_reference)):
            continue
        seen = conversations_seen(tenant_id).subquery()
        status = db.scalar(
            sa.select(seen.c.status).where(
                seen.c.id == UUID(row.conversation_reference)
            )
        )
        running = status is not None and status != Status.RESOLVED.value
        try:
            with conflict_savepoint(db):
                _give_back(db, tenant_id, row, queue, running, now)
        except (Conflict, IntegrityError):
            _LOG.warning("a conversation could not be handed back", exc_info=True)
            continue
        if running:
            given.append(row)
    return given


def _give_back(
    db: Session,
    tenant_id: UUID,
    row: ConversationAssignment,
    queue: UUID,
    running: bool,
    now: datetime,
) -> None:
    scope = TenantScope(tenant_id)
    if running:
        handed_on(
            db,
            tenant_id,
            UUID(row.conversation_reference),
            UUID(row.agent_reference),
            now,
        )
    release_conversation(
        db,
        scope=scope,
        command=ReleaseConversation(row.id, now, "left_queue", "system"),
    )
    held = db.get(InboxQueue, queue)
    if running and held is not None and held.active:
        # their place is by when they first came in, not by this
        came = db.scalar(
            sa.select(sa.func.max(InboxQueueEntry.entered_at)).where(
                InboxQueueEntry.tenant_id == tenant_id,
                InboxQueueEntry.queue_id == queue,
                InboxQueueEntry.conversation_reference == row.conversation_reference,
            )
        )
        admit_to_queue(
            db,
            scope=scope,
            command=AdmitToQueue(queue, row.conversation_reference, came),
        )


def install() -> None:
    bind_team_of(_team)
    install_assignment_port(_Assignment())
    install_team_names(team_name)
    install_queue_place(place)
