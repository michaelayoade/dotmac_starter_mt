"""The session reports usage counts, from the login server's accounting. Runs
exactly when services, network access and usage all run."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_network_access import SessionState
from dotmac_network_access.logins import holder_at, login_changed_at
from dotmac_network_access.models import (
    AccessCounting,
    AccessLogin,
    AccessSession,
    AccountingObservation,
)
from dotmac_network_access.service import (
    NEVER,
    STOPS,
    UNKNOWN_SERVER,
    UNPROVEN,
    counted,
    end_by_hand,
    kept_up_to,
    periods,
)
from dotmac_network_access.settings import LEFT_OVER_AFTER
from dotmac_usage.counting import SessionReport
from dotmac_usage.jobs import SESSION_FEED_POINT, Group
from sqlalchemy import Select, and_, or_, select
from sqlalchemy.orm import Session

from dotmac_services.contracts import ServiceStatus
from dotmac_services.models import ServiceInstance
from dotmac_services.ports import customer_at, handed_over_at


def _counted_rows(tenant_id: UUID) -> Select[tuple[AccountingObservation]]:
    """The reports usage may be told of."""
    return select(AccountingObservation).where(
        AccountingObservation.tenant_id == tenant_id,
        # no server named: put aside, never counted
        AccountingObservation.nas_ref != UNKNOWN_SERVER,
        # of no session (an older one's, or after its end): not counted
        or_(
            AccountingObservation.session_id.is_not(None),
            AccountingObservation.connection_ref.is_(None),
        ),
        # read while the sign-in server's clock was off: not counted
        or_(
            AccountingObservation.withheld.is_(None),
            AccountingObservation.withheld != "clock",
        ),
    )


class Sessions:
    """Session reports from the login server's accounting, by login name."""

    def kept(
        self,
        db: Session,
        tenant_id: UUID,
        *,
        since: datetime | None,
        after: tuple[datetime, UUID] | None,
        limit: int,
        until: datetime | None = None,
    ) -> Group:
        """Up to ``limit`` reports in the order they were kept."""
        at = AccountingObservation.kept_at
        query = _counted_rows(tenant_id).where(at.is_not(None))
        if since is not None:
            query = query.where(at >= since)
        if until is not None:
            query = query.where(at < until)
        return self._group(db, tenant_id, query, after, limit)

    def named_late(
        self,
        db: Session,
        tenant_id: UUID,
        since: datetime,
        *,
        made_since: datetime,
        after: tuple[datetime, UUID] | None,
        limit: int,
    ) -> Group:
        kept_at = AccountingObservation.kept_at
        query = (
            _counted_rows(tenant_id)
            .join(
                AccessLogin,
                and_(
                    AccessLogin.tenant_id == AccountingObservation.tenant_id,
                    AccessLogin.username == AccountingObservation.subject_ref,
                ),
            )
            .where(
                kept_at >= since,
                AccessLogin.created_at >= kept_at,
                AccessLogin.created_at >= made_since,
            )
        )
        return self._group(db, tenant_id, query, after, limit)

    def _group(
        self,
        db: Session,
        tenant_id: UUID,
        query: Select[tuple[AccountingObservation]],
        after: tuple[datetime, UUID] | None,
        limit: int,
    ) -> Group:
        at = AccountingObservation.kept_at
        if after is not None:
            query = query.where(
                or_(
                    at > after[0],
                    and_(at == after[0], AccountingObservation.id > after[1]),
                )
            )
        rows = db.scalars(
            query.order_by(at, AccountingObservation.id).limit(limit)
        ).all()
        return Group(
            self._handed(db, tenant_id, rows),
            (rows[-1].kept_at, rows[-1].id) if rows else None,
            len(rows) == limit,
        )

    def kept_up_to(self, db: Session, tenant_id: UUID) -> datetime | None:
        return kept_up_to(db, tenant_id=tenant_id)

    def _handed(
        self, db: Session, tenant_id: UUID, rows: Iterable[AccountingObservation]
    ) -> list[tuple[SessionReport, UUID | None]]:
        found = []
        counting = periods(db, tenant_id)
        for seen in rows:
            when = seen.observed_at
            when = when if when.tzinfo else when.replace(tzinfo=UTC)
            session = seen.session_id and db.get(AccessSession, seen.session_id)
            period = None
            if seen.connection_ref is not None:
                # only the connection that counts its access server
                period = counted(
                    counting.get(seen.nas_ref, []), seen.connection_ref, when
                )
                if period is None:
                    continue
            if session and session.use_state == NEVER:
                continue
            # who had the login when it was used, not who has it now
            service_id = _holder(db, tenant_id, seen.subject_ref, when)
            if service_id is None:
                continue
            began = None
            if session:
                began = _holder(db, tenant_id, seen.subject_ref, session.started_at)
            number = _counted_as(seen.session_ref, session, period)
            found.append(
                (
                    SessionReport(
                        source=seen.nas_ref,
                        session_ref=number,
                        service_id=service_id,
                        reported_at=when,
                        in_total=seen.input_octets,
                        out_total=seen.output_octets,
                        began=began,
                        started=_started(session, period),
                        ended=seen.event_kind in STOPS,
                        withheld=seen.withheld or "",
                        changed_at=_latest(
                            login_changed_at(db, tenant_id, seen.subject_ref, when),
                            handed_over_at(db, tenant_id, service_id, when),
                        ),
                        # a session is set where the service was begun
                        began_customer=began
                        and customer_at(
                            db, tenant_id, began, _aware(session.started_at)
                        ),
                    ),
                    # whose the service was then, not whose it is today
                    customer_at(db, tenant_id, service_id, when),
                )
            )
        return found

    def _end_left(self, db: Session, tenant_id: UUID) -> None:
        """A customer who left whose session never said stop, on a server that
        says nothing: closed by the clock, so that its months can be read."""
        spec = LEFT_OVER_AFTER
        days = int(str(resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id)))
        cut = datetime.now(UTC) - timedelta(days=days)
        silent = db.scalars(
            select(AccessSession).where(
                AccessSession.tenant_id == tenant_id,
                AccessSession.state == SessionState.ACTIVE.value,
                AccessSession.last_seen_at < cut,
            )
        ).all()
        for session in silent:
            service_id = _holder(
                db, tenant_id, session.subject_ref, session.last_seen_at
            )
            service = service_id and db.get(ServiceInstance, service_id)
            if not service or service.status != ServiceStatus.TERMINATED:
                continue
            ended = service.terminated_at
            if (
                ended is None
                or (ended if ended.tzinfo else ended.replace(tzinfo=UTC)) > cut
            ):
                continue
            end_by_hand(
                db,
                tenant_id=tenant_id,
                session_id=session.id,
                reason=f"The service ended and the session was silent {days} days",
                actor_ref="clock",
            )

    def ended_without_stop(
        self, db: Session, tenant_id: UUID, since: datetime
    ) -> Sequence[tuple[str, str]]:
        self._end_left(db, tenant_id)
        counting = periods(db, tenant_id)
        return [
            (row.nas_ref, _counted_as(row.session_ref, row, period))
            for row in db.scalars(
                select(AccessSession).where(
                    AccessSession.tenant_id == tenant_id,
                    AccessSession.state == SessionState.CLOSED.value,
                    AccessSession.closed_reason_code != "accounting-stop",
                    # silent for days before it was taken as over
                    AccessSession.closed_at >= since - timedelta(days=400),
                )
            )
            # under every name its connection was counted by
            for period in [
                None,
                *(
                    one
                    for one in counting.get(row.nas_ref, [])
                    if one.connection_ref == row.connection_ref
                    and one.counts_from is not None
                ),
            ]
        ]


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _latest(*moments: datetime | None) -> datetime | None:
    found = [_aware(moment) for moment in moments if moment is not None]
    return max(found) if found else None


def _started(
    session: AccessSession | None, period: AccessCounting | None
) -> datetime | None:
    """When the session began, only where its whole first counter may be
    counted: its start established, and after counting there did. None: only
    what comes above its first counted report."""
    if not session or session.use_state == UNPROVEN:
        return None
    started = _aware(session.started_at)
    if period is not None and started < _aware(period.counts_from or period.from_at):
        return None
    return started


def _counted_as(
    number: str, session: AccessSession | None, period: AccessCounting | None
) -> str:
    """The name a session is counted under: a number used again is another
    session; those from before stay under the plain number, counted once. After
    a move it is another name, so it starts from a fresh first counter, also on
    the way back."""
    if not session or not session.connection_ref:
        return number
    if period is None or period.counts_from is None:
        return f"{number[:160]}#{session.id.hex}"
    return f"{number[:150]}#{session.id.hex}@{period.id.hex[:8]}"


def _holder(db: Session, tenant_id: UUID, name: str, moment: datetime) -> UUID | None:
    held = holder_at(db, tenant_id=tenant_id, username=name, moment=moment)
    try:
        return None if held is None else UUID(held)
    except ValueError:
        return None


module = ModuleManifest(
    code="services_sessions",
    version="0.1.0",
    joins=("services", "network_access", "usage"),
    effects=("none",),
    contributions=(
        Contribution(SESSION_FEED_POINT, Partner("services_sessions", Sessions())),
    ),
)

__all__ = ["Sessions", "module"]
