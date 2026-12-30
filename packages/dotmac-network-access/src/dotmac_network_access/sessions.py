"""Which session of one sign-in connection a report belongs to.

A session is one connection, access server, number, login and start (the
report's moment less its duration). Nothing is matched between connections. A
rule that is not sure only withholds a first counter: it never adds use."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_network_access.models import AccessSession, AccountingObservation

#: The kinds of report that end a session.
STOPS = frozenset({"stop", "closed"})
#: A session that ended with no stop seen: what it did after its last report
#: was not read. A newer report of it opens it again.
NO_STOP = "ended-without-stop"

#: What may be counted of a session. None: kept from before this was said.
PROVEN = "proven"
#: Its start is not established: its first counter is not counted.
UNPROVEN = "unproven"
#: Found late, or the same session under another address: shown only.
NEVER = "never"


def aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class Said:
    """What one report says, judged."""

    kind: str
    moment: datetime
    seconds: int
    input_octets: int
    output_octets: int
    #: The start the sign-in server's row says; None: it says none.
    began: datetime | None

    @property
    def start(self) -> datetime:
        return self.moment - timedelta(seconds=self.seconds)


def judged(
    *,
    kind: str,
    moment: datetime,
    seconds: int,
    input_octets: int,
    output_octets: int,
    began: datetime | None,
    updated: datetime | None,
    stopped: datetime | None,
    near: timedelta,
) -> Said:
    """A stop dated before the start, or updated after by more than the
    tolerance, is no stop. A report no later than its start counts nothing."""
    began = None if began is None else aware(began)
    if stopped is not None:
        stopped = aware(stopped)
        if (began is not None and stopped < began) or (
            updated is not None and aware(updated) - stopped > near
        ):
            kind = "interim" if kind in STOPS else kind
    if began is not None and moment <= began:
        return Said("start", moment, 0, 0, 0, began)
    return Said(kind, moment, seconds, input_octets, output_octets, began)


@dataclass(frozen=True, slots=True)
class Found:
    """``session`` None with ``new`` False: a report of no session."""

    session: AccessSession | None = None
    new: bool = False
    #: False: only ends the session; its counters and times are not taken.
    takes: bool = True
    #: Of a new one: what may be counted of it.
    use: str = UNPROVEN
    #: A new one that is over already and ends nothing that runs.
    over: bool = False
    #: Placed by a rule that proves nothing, and its own start not established:
    #: its counters count nobody.
    unproven: bool = False


def off(one: AccessSession, start: datetime) -> timedelta:
    """How far a start is from the ones known of a session."""
    known = [aware(one.started_at)]
    if one.also_started_at is not None:
        known.append(aware(one.also_started_at))
    return min(abs(moment - start) for moment in known)


def _below(said: Said, one: AccessSession) -> bool:
    return (
        said.input_octets < one.input_octets or said.output_octets < one.output_octets
    )


def _proof(said: Said, near: timedelta) -> str:
    if said.kind == "start" and not (said.input_octets or said.output_octets):
        return PROVEN
    if said.began is not None and said.seconds and abs(said.start - said.began) <= near:
        return PROVEN
    return UNPROVEN


def proven_by(one: AccessSession, said: Said, near: timedelta) -> None:
    """A later report establishes the start: it agrees with the row's, or two
    reports more than the tolerance apart agree on it."""
    if one.use_state != UNPROVEN or off(one, said.start) > near:
        return
    first = one.first_seen_at
    if _proof(said, near) == PROVEN or (
        said.seconds and first is not None and abs(said.moment - aware(first)) > near
    ):
        one.use_state = PROVEN


def place(
    db: Session,
    *,
    tenant_id: UUID,
    said: Said,
    login: str,
    nas_ref: str,
    number: str,
    source_ref: str,
    unique_ref: str | None,
    connection_ref: str | None,
    near: timedelta,
) -> Found:
    """The rules, in their order."""
    start = said.start
    rows = select(AccessSession).where(
        AccessSession.tenant_id == tenant_id,
        AccessSession.nas_ref == nas_ref,
        AccessSession.session_ref == number,
    )
    if connection_ref is not None:
        rows = rows.where(
            or_(
                AccessSession.connection_ref == connection_ref,
                AccessSession.connection_ref.is_(None),
            )
        )
    everyone = list(db.scalars(rows.with_for_update()))
    # one kept before the connection was is a named connection's only by proof
    mine = [
        one
        for one in everyone
        if one.subject_ref == login
        and (
            connection_ref is None
            or one.connection_ref is not None
            or off(one, start) <= near
        )
    ]
    of_number = [
        one
        for one in everyone
        if connection_ref is None or one.connection_ref == connection_ref
    ]

    def rows_session() -> tuple[AccessSession | None, datetime | None]:
        # reads every report of the session: only where a rule asks
        return _rows_session(
            db,
            tenant_id,
            mine,
            source_ref,
            connection_ref,
            said.began is not None or unique_ref is not None,
        )

    if said.kind in STOPS and _old_values(
        db, tenant_id, said, source_ref, connection_ref, near
    ):
        # counters and duration the row said under an earlier start
        return Found(rows_session()[0], takes=False)
    # 1. a known start
    known = [one for one in mine if off(one, start) <= near]
    if known:
        return Found(min(known, key=lambda s: (off(s, start), s.state != "active")))
    row_session, row_began = rows_session()
    # 2. a stop whose duration and row start disagree only ends the row's session
    if (
        said.kind in STOPS
        and said.began is not None
        and said.seconds
        and abs(start - said.began) > near
    ):
        return Found(row_session, takes=False)
    # 3. same row, same row start, duration not gone back: whatever the clock says
    if (
        row_session is not None
        and said.began is not None
        and row_began is not None
        and abs(aware(row_began) - said.began) <= near
        and said.seconds >= (row_session.seconds or 0)
    ):
        row_session.also_started_at = start
        return Found(row_session)
    # 4. no duration
    if not said.seconds and said.kind != "start":
        if row_session is not None:
            return Found(row_session)
        return Found(new=True, use=UNPROVEN)
    # 5. began before an earlier session's counter last rose
    rose = [
        one
        for one in mine
        if one.rose_at is not None
        and aware(one.started_at) < start
        and aware(one.rose_at) > start
    ]
    if rose:
        return Found(
            max(rose, key=lambda s: aware(s.rose_at)),  # type: ignore[arg-type]
            unproven=_proof(said, near) != PROVEN,
        )
    # 6. dated after a later session of the number began: of no session
    later = [one for one in of_number if aware(one.started_at) > start + near]
    if any(said.moment > aware(one.started_at) for one in later):
        return Found()
    # 7. an earlier one with no true stop, neither counters nor duration below it
    if said.kind != "start":
        earlier = [
            one
            for one in mine
            if aware(one.started_at) < start
            and one.closed_reason_code != "accounting-stop"
            and not _below(said, one)
            and said.seconds >= (one.seconds or 0)
        ]
        if earlier:
            return Found(
                max(earlier, key=lambda s: aware(s.started_at)),
                unproven=_proof(said, near) != PROVEN,
            )
    # 8. a new one. Found late it is over and ends nothing; where the later one
    # is this login's it may be that one's: shown only
    use = _proof(said, near)
    if any(one.subject_ref == login for one in later):
        use = NEVER
    return Found(new=True, use=use, over=bool(later))


def _rows_session(
    db: Session,
    tenant_id: UUID,
    mine: list[AccessSession],
    source_ref: str,
    connection_ref: str | None,
    is_a_row: bool,
) -> tuple[AccessSession | None, datetime | None]:
    """The session the sign-in server's row last belonged to, and the start the
    row said then."""
    held = {one.id: one for one in mine}
    if not held or not is_a_row:
        return None, None
    found = db.execute(
        select(AccountingObservation.session_id, AccountingObservation.row_started_at)
        .where(
            AccountingObservation.tenant_id == tenant_id,
            AccountingObservation.source_ref == source_ref,
            AccountingObservation.connection_ref == connection_ref,
            AccountingObservation.session_id.in_(held),
        )
        .order_by(AccountingObservation.observed_at.desc())
        .limit(1)
    ).first()
    return (None, None) if found is None else (held[found[0]], found[1])


def _old_values(
    db: Session,
    tenant_id: UUID,
    said: Said,
    source_ref: str,
    connection_ref: str | None,
    near: timedelta,
) -> bool:
    """The row said these counters and this duration under an earlier start."""
    if said.began is None or not (said.input_octets or said.output_octets):
        return False
    return bool(
        db.scalar(
            select(func.count())
            .select_from(AccountingObservation)
            .where(
                AccountingObservation.tenant_id == tenant_id,
                AccountingObservation.source_ref == source_ref,
                AccountingObservation.connection_ref == connection_ref,
                AccountingObservation.row_started_at < said.began - near,
                AccountingObservation.input_octets == said.input_octets,
                AccountingObservation.output_octets == said.output_octets,
                AccountingObservation.session_seconds == said.seconds,
            )
        )
    )


def under_two_addresses(
    db: Session, tenant_id: UUID, one: AccessSession, near: timedelta
) -> bool:
    """One access server under two addresses: the same login, number and start
    under another name, running or over. The one kept first is counted. Each of
    two connections' clocks may be off by the tolerance."""
    return any(
        abs(aware(twin.started_at) - aware(one.started_at))
        <= (near if twin.connection_ref == one.connection_ref else 2 * near)
        # a row kept from before is another's twin only where that one was
        # heard lately: a dead one must not silence the one that still reports
        and (
            one.use_state is not None
            or aware(twin.last_seen_at)
            >= aware(one.last_seen_at) - timedelta(days=1)
        )
        for twin in db.scalars(
            select(AccessSession).where(
                AccessSession.tenant_id == tenant_id,
                AccessSession.subject_ref == one.subject_ref,
                AccessSession.session_ref == one.session_ref,
                AccessSession.nas_ref != one.nas_ref,
                AccessSession.id != one.id,
                or_(
                    AccessSession.use_state.is_(None),
                    AccessSession.use_state != NEVER,
                ),
            )
        )
    )


__all__ = [
    "NEVER",
    "NO_STOP",
    "PROVEN",
    "STOPS",
    "UNPROVEN",
    "Found",
    "Said",
    "aware",
    "judged",
    "place",
    "proven_by",
    "under_two_addresses",
]
