"""The history is sealed by the hour, so that a later change to it shows.

A job seals each closed hour: a hash over the hour's history rows and over the
seal before. Seals are only ever added: the application's database role may read
and insert them, nothing else. Once a day the chain of all seals is worked out
again, and the rows of what is new, of the newest week and of a turning part of
the older hours: each is read again within ``TURNS`` checks. After a check that
found something, every row is read until nothing is found. A lawful removal
writes a seal of its own, so the check names what was removed instead of
failing.

A line's time is when its save began, so a long save can end after its hour was
sealed. The next round seals such a line by itself and names it as come late.

What it cannot show: a change made before the hour was sealed, and one by
somebody who owns the database and remakes the chain.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any, Final
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.models import AuditSeal, AuditSealCheck, Tenant

logger = logging.getLogger(__name__)

HOUR: Final = "hour"
REMOVAL: Final = "removal"
LATE: Final = "late"
#: No save runs longer: a line that turns up in an hour sealed longer ago than
#: this was added afterwards.
LATE_WITHIN: Final = timedelta(days=1)
#: An hour is sealed once it ended this long ago, so that few lines come late.
GRACE: Final = timedelta(hours=1)
CHECK_EVERY: Final = timedelta(days=1)
#: History older than this and in no seal means sealing does not work.
UNSEALED_AFTER: Final = timedelta(hours=3)
NEWEST: Final = timedelta(days=7)
TURNS: Final = 30
_AT_ONCE: Final = 200
#: What a row's hash is over, in this order. Never change it: a column added to
#: the history later is not part of the seals made before it.
_FIELDS: Final = (
    "id",
    "tenant_id",
    "actor_type",
    "actor_id",
    "actor_label",
    "actor_party_id",
    "source_application",
    "action",
    "entity_type",
    "entity_id",
    "request_id",
    "status_code",
    "is_success",
    "ip_address",
    "user_agent",
    "details",
    "occurred_at",
    "created_at",
)


def _utc(at: datetime) -> datetime:
    return (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(UTC)


def _plain(value: object) -> object:
    if isinstance(value, datetime):
        return _utc(value).isoformat()
    return str(value) if isinstance(value, UUID) else value


def _digest(value: object) -> str:
    said = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    return sha256(said.encode()).hexdigest()


def row_hash(row: Any) -> str:
    return _digest([_plain(getattr(row, name)) for name in _FIELDS])


def seal_hash(seal: Any) -> str:
    return _digest(
        [
            seal.previous,
            str(seal.tenant_id),
            seal.number,
            seal.kind,
            _plain(seal.lower_at),
            _plain(seal.upper_at),
            seal.entries,
            seal.note,
            seal.by,
        ]
    )


def _rows(
    db: Session, tenant_id: UUID, lower: datetime | None, upper: datetime
) -> Sequence[Any]:
    """The history rows of one seal's time; the first also takes the rows whose
    time was never kept."""
    at = AuditEvent.created_at
    if lower is None:
        when = or_(at.is_(None), at < upper)
    else:
        when = (at >= lower) & (at < upper)
    return db.scalars(
        select(AuditEvent)
        .where(AuditEvent.tenant_id == tenant_id, when)
        .order_by(AuditEvent.id)
    ).all()


def _last(db: Session, tenant_id: UUID, kind: str | None = None) -> Any:
    query = select(AuditSeal).where(AuditSeal.tenant_id == tenant_id)
    if kind is not None:
        query = query.where(AuditSeal.kind == kind)
    return db.scalar(query.order_by(AuditSeal.number.desc()).limit(1))


def _append(
    db: Session,
    tenant_id: UUID,
    kind: str,
    entries: Mapping[str, str],
    *,
    lower: datetime | None = None,
    upper: datetime | None = None,
    note: str = "",
    by: str = "",
) -> AuditSeal:
    before = _last(db, tenant_id)
    seal = AuditSeal(
        id=uuid4(),
        tenant_id=tenant_id,
        number=1 if before is None else before.number + 1,
        kind=kind,
        lower_at=lower,
        upper_at=upper,
        entries=dict(entries),
        previous="" if before is None else before.seal,
        note=note,
        by=by,
    )
    seal.seal = seal_hash(seal)
    db.add(seal)
    db.flush()  # one number each: a second sealer at the same time fails here
    return seal


def _next_upper(
    db: Session, tenant_id: UUID, lower: datetime | None, cutoff: datetime
) -> datetime | None:
    """The end of the next closed hour that has rows; None: nothing to seal."""
    at = AuditEvent.created_at
    mine = AuditEvent.tenant_id == tenant_id
    query = select(func.min(at)).where(mine, at < cutoff)
    if lower is not None:
        query = query.where(at >= lower)
    found = db.scalar(query)
    if found is not None:
        found = found if found.tzinfo else found.replace(tzinfo=UTC)
        hour = found.astimezone(UTC).replace(minute=0, second=0, microsecond=0)
        return hour + timedelta(hours=1)
    if lower is None and db.scalar(
        select(AuditEvent.id).where(mine, at.is_(None)).limit(1)
    ):
        return cutoff
    return None


def _seal_late(db: Session, tenant_id: UUID, sealed_to: datetime) -> None:
    """The lines that reached sealed time after their seal was made."""
    since = sealed_to - LATE_WITHIN
    held: set[str] = set()
    for entries in db.scalars(
        select(AuditSeal.entries).where(
            AuditSeal.tenant_id == tenant_id,
            AuditSeal.kind.in_((HOUR, LATE)),
            AuditSeal.upper_at > since,
        )
    ):
        held.update(entries)
    late = {
        str(row.id): row_hash(row)
        for row in _rows(db, tenant_id, since, sealed_to)
        if str(row.id) not in held
    }
    if late:
        _append(db, tenant_id, LATE, late, upper=sealed_to)


def seal_closed_hours(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Seal what is closed and not sealed yet, oldest first. Safe to repeat."""
    cutoff = (now - GRACE).astimezone(UTC).replace(minute=0, second=0, microsecond=0)
    last = _last(db, tenant_id, HOUR)
    lower = None if last is None else last.upper_at
    if lower is not None and lower.tzinfo is None:
        lower = lower.replace(tzinfo=UTC)
    if lower is not None:
        _seal_late(db, tenant_id, lower)
    made = 0
    while made < _AT_ONCE:
        upper = _next_upper(db, tenant_id, lower, cutoff)
        if upper is None:
            break
        entries = {
            str(row.id): row_hash(row) for row in _rows(db, tenant_id, lower, upper)
        }
        _append(db, tenant_id, HOUR, entries, lower=lower, upper=upper)
        lower, made = upper, made + 1
    return made


def record_lawful_removal(
    db: Session, tenant_id: UUID, ids: Iterable[UUID], *, why: str, by: str
) -> None:
    """Whoever removes or blanks history rows under the law calls this in the
    same save: the check then names them instead of failing."""
    named = {str(found): "" for found in ids}
    if not named or not why.strip() or not by.strip():
        raise ValueError("a removal names its rows, why and who")
    _append(db, tenant_id, REMOVAL, named, note=why.strip()[:255], by=by[:160])


@dataclass(frozen=True, slots=True)
class Checked:
    seals: int
    #: Rows gone or changed under a removal seal.
    removed: int
    problems: tuple[str, ...]
    #: Lines sealed by themselves, after their hour.
    late: int = 0


def _compare(
    held: Mapping[str, str], there: Mapping[str, str], excused: set[str]
) -> tuple[int, int, int, int]:
    """``(removed, changed, added, lawful)`` of one hour."""
    gone = held.keys() - there.keys()
    other = {key for key in held.keys() & there.keys() if held[key] != there[key]}
    return (
        len(gone - excused),
        len(other - excused),
        len(there.keys() - held.keys()),
        len((gone | other) & excused),
    )


def _too_old(rows: Iterable[Any], upper: datetime) -> int:
    """Lines no save could have brought this late."""
    first = _utc(upper) - LATE_WITHIN
    return sum(
        1 for row in rows if row.created_at is None or _utc(row.created_at) < first
    )


def check(
    db: Session,
    tenant_id: UUID,
    *,
    now: datetime | None = None,
    known: int = 0,
    turn: int | None = None,
    stop: threading.Event | None = None,
) -> Checked | None:
    """The seals worked out again. It only reads. With ``turn`` the rows of an
    old seal are read in its turn only; ``known`` is how many seals the check
    before had. None: asked to stop."""
    newest = (now or datetime.now(UTC)) - NEWEST
    mine = AuditSeal.tenant_id == tenant_id
    excused: set[str] = set()
    for entries in db.scalars(
        select(AuditSeal.entries).where(mine, AuditSeal.kind == REMOVAL)
    ):
        excused.update(entries)
    came_late: set[str] = set()
    for entries in db.scalars(
        select(AuditSeal.entries).where(mine, AuditSeal.kind == LATE)
    ):
        came_late.update(entries)
    numbers = db.scalars(
        select(AuditSeal.id).where(mine).order_by(AuditSeal.number)
    ).all()
    problems: list[str] = []
    previous, lawful, sealed_to = "", 0, None
    for position, seal_id in enumerate(numbers, start=1):
        if stop is not None and stop.is_set():
            return None
        seal = db.get(AuditSeal, seal_id)
        assert seal is not None
        if seal.number != position:
            problems.append(f"seal {position} is missing")
            break
        if seal.previous != previous or seal_hash(seal) != seal.seal:
            problems.append(f"seal {seal.number} was changed")
        previous = seal.seal
        if seal.kind == REMOVAL:
            continue
        if seal.kind == HOUR:
            if seal.lower_at != sealed_to:
                problems.append(f"seal {seal.number} leaves a gap")
            sealed_to = seal.upper_at
        elif seal.upper_at is None or seal.upper_at != sealed_to:
            # a late seal is made for the hours sealed until then, never others
            problems.append(f"seal {seal.number}: late for hours that were not")
        if not (
            turn is None
            or seal.number > known
            or seal.upper_at is None
            or _utc(seal.upper_at) >= newest
            or seal.number % TURNS == turn % TURNS
        ):
            db.expunge(seal)
            continue
        added_late = 0
        if seal.kind == HOUR:
            # a line that came late is held by its own seal
            there = {
                str(row.id): row_hash(row)
                for row in _rows(db, tenant_id, seal.lower_at, seal.upper_at)
                if str(row.id) in seal.entries or str(row.id) not in came_late
            }
        else:
            rows = db.scalars(
                select(AuditEvent).where(
                    AuditEvent.tenant_id == tenant_id,
                    AuditEvent.id.in_([UUID(key) for key in seal.entries]),
                )
            ).all()
            if seal.upper_at is not None:
                added_late = _too_old(rows, seal.upper_at)
            there = {str(row.id): row_hash(row) for row in rows}
        removed, changed, added, named = _compare(seal.entries, there, excused)
        lawful += named
        said = [
            f"{count} {word}"
            for count, word in (
                (removed, "removed"),
                (changed, "changed"),
                (added + added_late, "added"),
            )
            if count
        ]
        if said:
            problems.append(f"seal {seal.number}: {', '.join(said)}")
        db.expunge(seal)
    return Checked(len(numbers), lawful, tuple(problems), len(came_late))


def _check_due(db: Session, tenant_id: UUID, now: datetime) -> bool:
    last = db.scalar(
        select(func.max(AuditSealCheck.checked_at)).where(
            AuditSealCheck.tenant_id == tenant_id
        )
    )
    if last is None:
        return True
    last = last if last.tzinfo else last.replace(tzinfo=UTC)
    return now - last >= CHECK_EVERY


def seal_every_company(runtime: Any, *, stop: threading.Event) -> int:
    """The relay's hourly round: seal, and once a day check. One company's
    failure does not stop the others."""
    with runtime.resolver_session() as db:
        companies = list(db.scalars(select(Tenant.id)))
    made = 0
    for tenant_id in companies:
        if stop.is_set():
            break
        now = datetime.now(UTC)
        try:
            with runtime.tenant_session(tenant_id) as db:
                made += seal_closed_hours(db, tenant_id, now)
        except Exception as exc:
            logger.error(
                "sealing failed for tenant %s: %s", tenant_id, type(exc).__name__
            )
        # a failing seal does not skip the check, nor the other way round
        try:
            with runtime.tenant_session(tenant_id) as db:
                if _check_due(db, tenant_id, now):
                    before = db.scalar(
                        select(AuditSealCheck)
                        .where(AuditSealCheck.tenant_id == tenant_id)
                        .order_by(AuditSealCheck.checked_at.desc())
                        .limit(1)
                    )
                    done = db.scalar(
                        select(func.count())
                        .select_from(AuditSealCheck)
                        .where(AuditSealCheck.tenant_id == tenant_id)
                    )
                    # everything the first time, and while something is wrong
                    whole = before is None or before.problems > 0
                    found = check(
                        db,
                        tenant_id,
                        now=now,
                        known=0 if before is None else before.seals,
                        turn=None if whole else done,
                        stop=stop,
                    )
                    if found is None:
                        break
                    db.add(
                        AuditSealCheck(
                            id=uuid4(),
                            tenant_id=tenant_id,
                            checked_at=now,
                            seals=found.seals,
                            problems=len(found.problems),
                            removed=found.removed,
                            late=found.late,
                            said="; ".join(found.problems)[:1000],
                        )
                    )
                    if found.problems:
                        logger.error("the history's seals do not match its rows")
        except Exception as exc:
            logger.error(
                "checking the seals failed for tenant %s: %s",
                tenant_id,
                type(exc).__name__,
            )
    return made


__all__ = [
    "Checked",
    "check",
    "record_lawful_removal",
    "row_hash",
    "seal_closed_hours",
    "seal_every_company",
    "seal_hash",
]
