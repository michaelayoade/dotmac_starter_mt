"""The measured moments of a conversation, written as they happen.

A conversation lasts for ever; a round runs from the customer's message, or its
reopening, to its end. Who is on a line is the person who did it then; the
customer, a timer or a rule is nobody. Hours are the company's working hours,
split by whose turn it was: with us after the customer wrote, with the customer
after we answered.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.delivery_dispatch import DISPATCH_SENT, find_dispatch_by_key
from dotmac_kernel.work_calendar import calendar_for
from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session, aliased

from dotmac_inbox.lifecycle import Direction
from dotmac_inbox.models import (
    Conversation,
    ConversationFact,
    Message,
    answers_them,
)

FIRST_ANSWER = "first_answer"
SOLVED = "solved"
REOPENED = "reopened"
HANDED_ON = "handed_on"
RATED = "rated"

#: ``team_of(db, tenant_id, conversation_id)``: whose work it is now. Bound by
#: whoever keeps teams; without one, no team.
TeamOf = Callable[[Session, UUID, UUID], UUID | None]
_TEAM: list[TeamOf] = []


def bind_team_of(team_of: TeamOf) -> None:
    _TEAM[:] = [team_of]


#: ``who(db, tenant_id, conversation_id)``: who holds it, the persons of the
#: team it belongs to, and that team's own teams. Bound by whoever keeps them.
Who = Callable[
    [Session, UUID, UUID],
    tuple[UUID | None, tuple[UUID, ...], tuple[UUID, ...]],
]
_WHO: list[Who] = []


def bind_who(who: Who) -> None:
    _WHO[:] = [who]


def who_of(
    db: Session, tenant_id: UUID, conversation_id: UUID
) -> tuple[UUID | None, tuple[UUID, ...], tuple[UUID, ...]]:
    return _WHO[0](db, tenant_id, conversation_id) if _WHO else (None, (), ())


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _decimal(hours: float | None) -> Decimal | None:
    return None if hours is None else Decimal(str(round(hours, 2)))


def _write(
    db: Session,
    tenant_id: UUID,
    conversation_id: UUID,
    fact: str,
    at: datetime,
    person_id: UUID | None,
    *,
    hours: float | None = None,
    waiting: float | None = None,
    score: int | None = None,
) -> None:
    db.add(
        ConversationFact(
            tenant_id=tenant_id,
            conversation_id=conversation_id,
            fact=fact,
            at=at,
            person_id=person_id,
            team_id=_TEAM[0](db, tenant_id, conversation_id) if _TEAM else None,
            hours=_decimal(hours),
            waiting_hours=_decimal(waiting),
            score=score,
        )
    )


def _last(
    db: Session, tenant_id: UUID, conversation_id: UUID, fact: str
) -> datetime | None:
    at = db.scalar(
        select(ConversationFact.at)
        .where(
            ConversationFact.tenant_id == tenant_id,
            ConversationFact.conversation_id == conversation_id,
            ConversationFact.fact == fact,
        )
        .order_by(ConversationFact.at.desc())
        .limit(1)
    )
    return None if at is None else _aware(at)


def _said(
    db: Session, tenant_id: UUID, conversation_id: UUID, since: datetime | None
) -> list[tuple[str, datetime]]:
    """``(direction, when)`` in the order each reached the other side: ours
    counts from when it went, and what has not gone is left out."""
    query = select(Message).where(
        Message.tenant_id == tenant_id, Message.conversation_id == conversation_id
    )
    if since is not None:
        query = query.where(Message.occurred_at >= since)
    found = []
    for message in db.scalars(query.order_by(Message.occurred_at, Message.id)):
        at = message.occurred_at
        if message.direction == Direction.OUTBOUND.value:
            at = went_at(db, tenant_id, message)
        if at is not None:
            found.append((message.direction, _aware(at)))
    return sorted(found, key=lambda one: one[1])


def _turns(
    said: list[tuple[str, datetime]], until: datetime
) -> list[tuple[bool, datetime, datetime]]:
    """``(with us, from, to)`` for each stretch between the customer writing and
    our answer, and back. Notes are neither."""
    found: list[tuple[bool, datetime, datetime]] = []
    ours, since = None, None
    for direction, at in said:
        if direction not in (Direction.INBOUND.value, Direction.OUTBOUND.value):
            continue
        turn = direction == Direction.INBOUND.value
        if ours is None:
            ours, since = turn, at
        elif turn != ours:
            found.append((ours, since, at))
            ours, since = turn, at
    if ours is not None:
        found.append((ours, since, max(since, until)))
    return found


def _hours(db: Session, tenant_id: UUID, since: datetime, until: datetime) -> float:
    return calendar_for(db, tenant_id, "").hours_between(since, until)


def answered(
    db: Session,
    tenant_id: UUID,
    conversation_id: UUID,
    author_id: UUID,
    at: datetime,
) -> bool:
    """A person's first answer of this round to what the customer wrote.
    Only for a message that really went (`sent`)."""
    reopened = _last(db, tenant_id, conversation_id, REOPENED)
    done = _last(db, tenant_id, conversation_id, FIRST_ANSWER)
    if done is not None and (reopened is None or done >= reopened):
        return False
    asked = next(
        (
            when
            for direction, when in _said(db, tenant_id, conversation_id, reopened)
            if direction == Direction.INBOUND.value
        ),
        None,
    )
    if asked is None or asked > _aware(at):
        return False  # we wrote first: nobody was waiting
    _write(
        db,
        tenant_id,
        conversation_id,
        FIRST_ANSWER,
        at,
        author_id,
        hours=_hours(db, tenant_id, asked, _aware(at)),
    )
    return True


def went_at(db: Session, tenant_id: UUID, message: Message) -> datetime | None:
    """When a message of ours really went; None: it has not. A website chat is
    read by the visitor as written; anything else went when its delivery says
    sent, which may be days after it was typed. Queued or failed is no answer."""
    if message.channel == "webchat":
        return message.occurred_at
    base = f"inbox:{message.id}"
    last = find_dispatch_by_key(db, tenant_id, f"{base}:again") or (
        find_dispatch_by_key(db, tenant_id, base)
    )
    if last is None or last.status != DISPATCH_SENT:
        return None
    return last.terminal_at or message.occurred_at


def sent(db: Session, tenant_id: UUID, message: Message) -> bool:
    """Whether a message of ours really went."""
    return went_at(db, tenant_id, message) is not None


def first_sent(
    db: Session, tenant_id: UUID, conversation_id: UUID
) -> tuple[datetime | None, Message | None, datetime | None]:
    """Of the current round: when the customer first wrote, and the message a
    person wrote after that which went first, with when it went. A rule's
    message has no author, a visit's writing is no answer."""
    reopened = _last(db, tenant_id, conversation_id, REOPENED)
    here = [
        Message.tenant_id == tenant_id,
        Message.conversation_id == conversation_id,
    ]
    if reopened is not None:
        here.append(Message.occurred_at >= reopened)
    asked = db.scalar(
        select(func.min(Message.occurred_at)).where(
            *here, Message.direction == Direction.INBOUND.value
        )
    )
    if asked is None:
        return None, None, None
    written = db.scalars(
        select(Message)
        .where(
            *here,
            Message.direction == Direction.OUTBOUND.value,
            Message.author_id.is_not(None),
            answers_them(),
            Message.occurred_at >= asked,
        )
        .order_by(Message.occurred_at, Message.id)
    )
    first, at = None, None
    for message in written:
        if at is not None and _aware(message.occurred_at) >= at:
            break  # typed after one had gone: it can't have gone before
        went = went_at(db, tenant_id, message)
        if went is not None and (at is None or _aware(went) < at):
            first, at = message, _aware(went)
    return _aware(asked), first, at


def answered_before(db: Session, tenant_id: UUID, conversation_id: UUID) -> bool:
    """Whether a person's message really went in an earlier round."""
    reopened = _last(db, tenant_id, conversation_id, REOPENED)
    if reopened is None:
        return False
    written = db.scalars(
        select(Message).where(
            Message.tenant_id == tenant_id,
            Message.conversation_id == conversation_id,
            Message.direction == Direction.OUTBOUND.value,
            Message.author_id.is_not(None),
            answers_them(),
            Message.occurred_at < reopened,
        )
    )
    return any(sent(db, tenant_id, message) for message in written)


def count_sent(db: Session, tenant_id: UUID, since: datetime) -> int:
    """The first answers whose delivery has since said sent. A website chat's is
    counted as it is written; nothing older than ``since`` is looked at, so what
    was counted or not before stays."""
    fact, again = aliased(ConversationFact), aliased(ConversationFact)
    counted = exists().where(
        fact.tenant_id == tenant_id,
        fact.conversation_id == Message.conversation_id,
        fact.fact == FIRST_ANSWER,
        ~exists().where(
            again.tenant_id == tenant_id,
            again.conversation_id == fact.conversation_id,
            again.fact == REOPENED,
            again.at > fact.at,
        ),
    )
    waiting = db.scalars(
        select(Message.conversation_id)
        .where(
            Message.tenant_id == tenant_id,
            Message.direction == Direction.OUTBOUND.value,
            Message.author_id.is_not(None),
            Message.channel != "webchat",
            Message.occurred_at >= since,
            answers_them(),
            ~counted,
        )
        .distinct()
    ).all()
    done = 0
    for conversation_id in waiting:
        # locked, as whoever writes or moves it does
        db.get(Conversation, conversation_id, with_for_update=True)
        _, message, went = first_sent(db, tenant_id, conversation_id)
        if message is None or went is None or message.author_id is None:
            continue
        if _aware(message.occurred_at) < since:
            continue
        done += answered(db, tenant_id, conversation_id, message.author_id, went)
    return done


def moved(
    db: Session,
    tenant_id: UUID,
    conversation_id: UUID,
    was: str,
    now: str,
    at: datetime,
    person_id: UUID | None,
) -> None:
    """Ended, or opened again after an end."""
    if now == "resolved" and was != "resolved":
        since = _last(db, tenant_id, conversation_id, REOPENED)
        stretches = _turns(_said(db, tenant_id, conversation_id, since), _aware(at))
        spent = {True: 0.0, False: 0.0}
        for ours, start, end in stretches:
            spent[ours] += _hours(db, tenant_id, start, end)
        _write(
            db,
            tenant_id,
            conversation_id,
            SOLVED,
            at,
            person_id,
            hours=spent[True],
            waiting=spent[False],
        )
    elif was == "resolved" and now != "resolved":
        _write(db, tenant_id, conversation_id, REOPENED, at, person_id)


def handed_on(
    db: Session,
    tenant_id: UUID,
    conversation_id: UUID,
    from_person: UUID,
    at: datetime,
) -> None:
    """It left a person for another or for nobody: counted for who had it."""
    _write(db, tenant_id, conversation_id, HANDED_ON, at, from_person)


def team_of(db: Session, tenant_id: UUID, conversation_id: UUID) -> UUID | None:
    """Whose work it is now; no team where nobody keeps teams."""
    return _TEAM[0](db, tenant_id, conversation_id) if _TEAM else None


def rated(
    db: Session,
    tenant_id: UUID,
    conversation_id: UUID,
    person_id: UUID | None,
    score: int,
    at: datetime,
) -> None:
    _write(db, tenant_id, conversation_id, RATED, at, person_id, score=score)


__all__ = [
    "FIRST_ANSWER",
    "HANDED_ON",
    "RATED",
    "REOPENED",
    "SOLVED",
    "TeamOf",
    "answered",
    "count_sent",
    "answered_before",
    "first_sent",
    "sent",
    "bind_team_of",
    "bind_who",
    "who_of",
    "handed_on",
    "moved",
    "rated",
    "went_at",
]
