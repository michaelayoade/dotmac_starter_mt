"""Completeness: UTC-day windows, opening-seal reconciliation and the close guard.

A producer emits exactly one consequence per fact (including ``no_posting``), so
the count of intake rows for a UTC day equals the producer's count of facts for
that day, and a chained digest over (document id, version, consequence digest)
in ``sequence`` order must match too. A window is ``reconciled`` only when both
sides are equal; a reconciled window reopens as ``mismatch`` when EITHER side
later changes (a back-dated fact, a lost delivery), so the evidence is never
stale (R1 S2 / R1b S2b).

Chaining rule: A1's ``sequence_ordered`` then ``summary_chain_digest`` over the
day's consequences as ``(sequence, document_id, version, source.fingerprint)``.
The count is the number of entries; an empty day is ``(0, "0" * 64)``. The
window of a consequence is the UTC date of ``occurred_at``. ``chain_digest``
here returns ``(count, digest)``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.settings_models import DomainSetting
from dotmac_kernel.settings_resolver import get_spec
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting.contracts import PostingIntakeIncomplete
from dotmac_accounting.models import (
    FiscalPeriod,
    PostingIntakeRow,
    PostingIntakeWindow,
    PostingOpeningSeal,
)
from dotmac_accounting.posting_contract import (
    OpeningAdmission,
    OpeningSealSummary,
    WindowState,
    WindowSummary,
    canonical_json_bytes,
    sequence_ordered,
    summary_chain_digest,
)
from dotmac_accounting.posting_health import (
    ObservationCode,
    ObservationSeverity,
    PostingHealthSink,
    PostingObservation,
    emit,
)
from dotmac_accounting.posting_settings import DOMAIN, POSTING_TIMEZONE

GENESIS: Final = "0" * 64


def aware(value: datetime) -> datetime:
    """Datetimes read back from SQLite are naive UTC; normalise to aware UTC."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


#: Digest an intake side reports when two of its rows share a ``sequence``
#: (R1b section 14: the item set of a summary has unique sequences; a duplicate is
#: a mismatch, so the stable-sort tie order never matters).
DUPLICATE_SEQUENCE_DIGEST: Final = hashlib.sha256(b"duplicate_sequence").hexdigest()


def chain_digest(
    entries: Iterable[tuple[Sequence[str], str, str, str]],
) -> tuple[int, str]:
    """``(count, digest)`` of ``(sequence, document_id, version, fingerprint)``:
    A1's ``sequence_ordered`` then ``summary_chain_digest``. A duplicate
    ``sequence`` in the set yields ``DUPLICATE_SEQUENCE_DIGEST`` (never equal to a
    producer's chain), so the window or seal cannot reconcile."""
    rows = list(entries)
    if len({tuple(row[0]) for row in rows}) != len(rows):
        return len(rows), DUPLICATE_SEQUENCE_DIGEST
    return len(rows), summary_chain_digest(sequence_ordered(rows))


def _entry(row: PostingIntakeRow) -> tuple[Sequence[str], str, str, str]:
    return (list(row.sequence), row.document_id, row.version, row.source_fingerprint)


def day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=UTC)
    return start, start + timedelta(days=1)


def intake_side(db: Session, tenant_id: UUID, owner: str, day: date) -> tuple[int, str]:
    start, end = day_bounds(day)
    rows = db.scalars(
        select(PostingIntakeRow).where(
            PostingIntakeRow.tenant_id == tenant_id,
            PostingIntakeRow.owner == owner,
            PostingIntakeRow.occurred_at >= start,
            PostingIntakeRow.occurred_at < end,
        )
    )
    return chain_digest(_entry(row) for row in rows)


def _opening_rows(
    db: Session, tenant_id: UUID, owner: str, window_ref: str, admission: str
) -> list[PostingIntakeRow]:
    rows = db.scalars(
        select(PostingIntakeRow).where(
            PostingIntakeRow.tenant_id == tenant_id,
            PostingIntakeRow.owner == owner,
            PostingIntakeRow.disposition == "opening",
        )
    )
    out: list[PostingIntakeRow] = []
    for row in rows:
        opening: Any = (row.payload or {}).get("opening") or {}
        if opening.get("window_ref") == window_ref and (
            opening.get("admission") == admission
        ):
            out.append(row)
    return out


def seal_intake_side(
    db: Session, tenant_id: UUID, owner: str, window_ref: str
) -> tuple[int, str]:
    rows = _opening_rows(db, tenant_id, owner, window_ref, "pre_seal")
    return chain_digest(_entry(row) for row in rows)


def _observe(
    sink: PostingHealthSink | None,
    code: ObservationCode,
    tenant_id: UUID,
    owner: str,
    key: str,
    detail: dict[str, str | int],
) -> None:
    emit(
        sink,
        PostingObservation(
            code=code,
            severity=ObservationSeverity.CRITICAL,
            tenant_id=tenant_id,
            owner=owner,
            key=key,
            detail=detail,
        ),
    )


def _settled(day: date, settle_seconds: int, now: datetime) -> bool:
    return now >= day_bounds(day)[1] + timedelta(seconds=settle_seconds)


def _next_state(
    old_state: str,
    old_reconciled_at: datetime | None,
    intake: tuple[int, str],
    producer: tuple[int, str] | None,
    *,
    settled: bool,
    now: datetime,
) -> tuple[str, datetime | None]:
    if producer is None:
        return ("open" if old_state == "open" else old_state), old_reconciled_at
    if intake == producer:
        if old_state == "reconciled":
            return "reconciled", old_reconciled_at
        return "reconciled", now
    if old_state in {"reconciled", "mismatch"} or settled:
        return "mismatch", old_reconciled_at
    return "open", old_reconciled_at


def refresh_window(
    db: Session,
    *,
    tenant_id: UUID,
    owner: str,
    window: PostingIntakeWindow,
    producer: tuple[int, str] | None,
    settle_seconds: int,
    now: datetime,
    health: PostingHealthSink | None,
) -> WindowState:
    """Recompute the intake side of ``window``, apply ``producer`` (or keep its
    stored producer side) and move its state. Emits an observation on mismatch."""
    intake = intake_side(db, tenant_id, owner, window.window_date)
    if producer is None and window.producer_count is not None:
        producer = (window.producer_count, window.producer_digest or GENESIS)
    state, reconciled_at = _next_state(
        window.state,
        window.reconciled_at,
        intake,
        producer,
        settled=_settled(window.window_date, settle_seconds, now),
        now=now,
    )
    window.intake_count, window.intake_digest = intake
    if producer is not None:
        window.producer_count, window.producer_digest = producer
    window.state = state
    window.reconciled_at = reconciled_at
    window.last_checked_at = now
    window.updated_at = now
    db.flush()
    if state == "mismatch":
        _observe(
            health,
            ObservationCode.WINDOW_MISMATCH,
            tenant_id,
            owner,
            f"window:{owner}:{window.window_date.isoformat()}",
            {"window_date": window.window_date.isoformat()},
        )
    return WindowState(state)


def get_window(
    db: Session, tenant_id: UUID, owner: str, day: date
) -> PostingIntakeWindow | None:
    return db.scalar(
        select(PostingIntakeWindow).where(
            PostingIntakeWindow.tenant_id == tenant_id,
            PostingIntakeWindow.owner == owner,
            PostingIntakeWindow.window_date == day,
        )
    )


def reconcile_window(
    db: Session,
    *,
    tenant_id: UUID,
    owner: str,
    summary: WindowSummary,
    settle_seconds: int,
    history_floor: date,
    now: datetime,
    health: PostingHealthSink | None,
) -> WindowState:
    if summary.count < 0 or len(summary.chained_digest) != 64:
        raise ValueError("window summary is malformed")
    if summary.window_date < history_floor:
        raise ValueError("window precedes the history floor")
    window = get_window(db, tenant_id, owner, summary.window_date)
    if window is None:
        window = PostingIntakeWindow(
            tenant_id=tenant_id,
            owner=owner,
            window_date=summary.window_date,
            state="open",
            intake_count=0,
            intake_digest=GENESIS,
            created_at=now,
            updated_at=now,
        )
        db.add(window)
        db.flush()
    return refresh_window(
        db,
        tenant_id=tenant_id,
        owner=owner,
        window=window,
        producer=(summary.count, summary.chained_digest),
        settle_seconds=settle_seconds,
        now=now,
        health=health,
    )


def touch_window_for_row(
    db: Session,
    *,
    tenant_id: UUID,
    owner: str,
    occurred_at: datetime,
    settle_seconds: int,
    now: datetime,
    health: PostingHealthSink | None,
) -> None:
    """A new row landed: if its day already has a window (the producer has
    spoken), recompute it. A reconciled day becomes ``mismatch`` (S2, intake
    side); a mismatching day heals when the sides become equal again."""
    window = get_window(db, tenant_id, owner, aware(occurred_at).date())
    if window is not None:
        refresh_window(
            db,
            tenant_id=tenant_id,
            owner=owner,
            window=window,
            producer=None,
            settle_seconds=settle_seconds,
            now=now,
            health=health,
        )


# ---- opening seal ----------------------------------------------------------


def get_seal(
    db: Session, tenant_id: UUID, owner: str, window_ref: str
) -> PostingOpeningSeal | None:
    return db.scalar(
        select(PostingOpeningSeal).where(
            PostingOpeningSeal.tenant_id == tenant_id,
            PostingOpeningSeal.owner == owner,
            PostingOpeningSeal.window_ref == window_ref,
        )
    )


def seal_statement_digest(seal: OpeningSealSummary) -> str:
    return hashlib.sha256(
        canonical_json_bytes(
            [
                seal.window_ref,
                aware(seal.sealed_at).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                seal.pre_seal_count,
                seal.chained_digest,
                list(seal.held_partition_keys),
            ]
        )
    ).hexdigest()


def stored_seal_digest(seal: PostingOpeningSeal) -> str:
    return hashlib.sha256(
        canonical_json_bytes(
            [
                seal.window_ref,
                aware(seal.sealed_at).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                seal.producer_count,
                seal.producer_digest,
                list(seal.held_partition_keys),
            ]
        )
    ).hexdigest()


def refresh_seal(
    db: Session,
    *,
    tenant_id: UUID,
    seal: PostingOpeningSeal,
    now: datetime,
    health: PostingHealthSink | None,
) -> WindowState:
    intake = seal_intake_side(db, tenant_id, seal.owner, seal.window_ref)
    producer = (seal.producer_count, seal.producer_digest)
    state, reconciled_at = _next_state(
        seal.state, seal.reconciled_at, intake, producer, settled=True, now=now
    )
    seal.intake_count, seal.intake_digest = intake
    seal.state = state
    seal.reconciled_at = reconciled_at
    seal.last_checked_at = now
    seal.updated_at = now
    db.flush()
    if state == "mismatch":
        _observe(
            health,
            ObservationCode.OPENING_SEAL_MISMATCH,
            tenant_id,
            seal.owner,
            f"seal:{seal.owner}:{seal.window_ref}",
            {"window_ref": seal.window_ref},
        )
    return WindowState(state)


def admission_of(row: PostingIntakeRow) -> tuple[str, OpeningAdmission] | None:
    opening: Any = (row.payload or {}).get("opening")
    if not opening:
        return None
    return str(opening["window_ref"]), OpeningAdmission(opening["admission"])


# ---- close guard -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GuardEvidence:
    owners: tuple[str, ...]
    days_checked: int

    def payload(self) -> dict[str, Any]:
        return {"owners": list(self.owners), "days_checked": self.days_checked}


def _settings_adopted() -> bool:
    """True once the assembly registered the ``accounting.posting`` specs (an
    assembly that never adopted the intake has no ``enabled.<owner>`` rows)."""
    try:
        get_spec(DOMAIN, POSTING_TIMEZONE.key)
    except Exception:
        return False
    return True


def _owners(db: Session, tenant_id: UUID) -> list[str]:
    owners: set[str] = set(
        db.scalars(
            select(PostingIntakeRow.owner)
            .where(PostingIntakeRow.tenant_id == tenant_id)
            .distinct()
        )
    )
    owners |= set(
        db.scalars(
            select(PostingIntakeWindow.owner)
            .where(PostingIntakeWindow.tenant_id == tenant_id)
            .distinct()
        )
    )
    if _settings_adopted():
        for key in db.scalars(
            select(DomainSetting.key).where(
                DomainSetting.tenant_id == tenant_id,
                DomainSetting.domain == DOMAIN,
                DomainSetting.is_active.is_(True),
                DomainSetting.key.like("enabled.%"),
            )
        ):
            owners.add(str(key).removeprefix("enabled."))
    return sorted(owners)


def period_utc_days(
    period_start: date, period_end: date, tz: Any, settle_seconds: int
) -> list[date]:
    first = datetime.combine(period_start, time.min, tzinfo=tz).astimezone(UTC)
    last = datetime.combine(
        period_end + timedelta(days=1), time.min, tzinfo=tz
    ).astimezone(UTC) + timedelta(seconds=settle_seconds)
    days: list[date] = []
    day = first.date()
    while datetime.combine(day, time.min, tzinfo=UTC) < last:
        days.append(day)
        day += timedelta(days=1)
    return days


def assert_posting_intake_complete(
    db: Session, *, tenant_id: UUID, period: FiscalPeriod, now: datetime
) -> GuardEvidence | None:
    """Refuse a period close while the posting intake is incomplete for it.

    Applies per owner that has any intake row, window or ``enabled.<owner>``
    setting; a tenant that never used the intake is unaffected (``None``). Raises
    ``PostingIntakeIncomplete`` (``posting_intake_incomplete``) when

    * any row whose business date falls in the period is ``received`` or
      ``waiting``; or
    * any UTC day of the period, up to its end plus ``settle_seconds``, lacks a
      ``reconciled`` window checked within ``rescan_days`` (``mismatch`` counts
      as incomplete).
    """
    owners = _owners(db, tenant_id)
    if not owners:
        return None
    from dotmac_accounting.posting_runtime import load_settings

    settings = load_settings(db, tenant_id)
    days = [
        d
        for d in period_utc_days(
            period.start_date,
            period.end_date,
            settings.timezone,
            settings.settle_seconds,
        )
        if d >= settings.history_floor
    ]
    now = aware(now)
    fresh_after = now - timedelta(days=settings.rescan_days)
    for owner in owners:
        pending = db.scalar(
            select(PostingIntakeRow.id)
            .where(
                PostingIntakeRow.tenant_id == tenant_id,
                PostingIntakeRow.owner == owner,
                PostingIntakeRow.business_date >= period.start_date,
                PostingIntakeRow.business_date <= period.end_date,
                PostingIntakeRow.state.in_(("received", "waiting")),
            )
            .limit(1)
        )
        if pending is not None:
            raise PostingIntakeIncomplete(f"{owner}: rows_not_terminal")
        windows = {
            w.window_date: w
            for w in db.scalars(
                select(PostingIntakeWindow).where(
                    PostingIntakeWindow.tenant_id == tenant_id,
                    PostingIntakeWindow.owner == owner,
                    PostingIntakeWindow.window_date.in_(days),
                )
            )
        }
        for day in days:
            window = windows.get(day)
            if window is None:
                raise PostingIntakeIncomplete(f"{owner}: window_missing")
            if window.state != "reconciled":
                raise PostingIntakeIncomplete(f"{owner}: window_{window.state}")
            checked = window.last_checked_at
            if checked is None or aware(checked) < fresh_after:
                raise PostingIntakeIncomplete(f"{owner}: window_stale")
    return GuardEvidence(owners=tuple(owners), days_checked=len(days))


__all__ = [
    "GENESIS",
    "GuardEvidence",
    "assert_posting_intake_complete",
    "chain_digest",
    "reconcile_window",
    "seal_statement_digest",
]
