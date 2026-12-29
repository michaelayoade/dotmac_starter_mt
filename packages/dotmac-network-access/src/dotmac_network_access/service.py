"""Flush-only access projection, observation, session, and drift owner."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Select, func, or_, select
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from dotmac_network_access import settings
from dotmac_network_access.contracts import (
    UNKNOWN_LOGIN,
    AccessDriftReport,
    AccessProjection,
    AccessState,
    AccessStateQuery,
    AccountingQuery,
    AccountingReceipt,
    AuthenticationOutcome,
    AuthenticationQuery,
    AuthenticationReceipt,
    CloseSession,
    ProjectAccessPolicy,
    ReconcileAccess,
    RecordAccounting,
    RecordAuthentication,
    RegisterNasAttachment,
    SessionQuery,
    SessionSnapshot,
    SessionState,
)
from dotmac_network_access.counting import chosen, counted, periods
from dotmac_network_access.models import (
    AccessEvent,
    AccessLogin,
    AccessProjectionRow,
    AccessReconciliation,
    AccessSession,
    AccountingObservation,
    AuthenticationObservation,
    NasAttachment,
)
from dotmac_network_access.sessions import (
    NEVER,
    NO_STOP,
    STOPS,
    UNPROVEN,
    Said,
    judged,
    place,
    proven_by,
    under_two_addresses,
)


class AccessError(ValueError):
    pass


class AccessNotFound(AccessError):
    pass


class AccessConflict(AccessError):
    pass


def _stored_utc(value: datetime) -> datetime:
    """Normalize SQLite's timezone-naive round-trip without weakening ingress.

    Ingress values are tz-aware; PostgreSQL returns them that way and SQLite
    does not. Comparing the two directly raises, so the STORED side is
    normalized at the point of comparison rather than the incoming side, which
    would quietly accept a naive value from a caller.
    """
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _clean(value: str, label: str) -> str:
    result = value.strip()
    if not result:
        raise AccessError(f"{label} must not be blank")
    return result


def _fingerprint(command: ProjectAccessPolicy) -> str:
    material = "\x1f".join(
        (
            command.subject_ref.strip(),
            command.desired_state.value,
            command.policy_code.strip(),
            command.policy_version.strip(),
            command.decision_ref.strip(),
            *(
                f"{key.strip()}={value.strip()}"
                for key, value in sorted(command.attributes)
            ),
        )
    )
    return hashlib.sha256(material.encode()).hexdigest()


def _event(
    db: Session,
    *,
    tenant_id: UUID,
    aggregate_ref: str,
    event_type: str,
    evidence_ref: str,
    payload: dict[str, str],
    occurred_at: datetime,
) -> None:
    db.add(
        AccessEvent(
            tenant_id=tenant_id,
            aggregate_ref=aggregate_ref,
            event_type=event_type,
            evidence_ref=evidence_ref,
            payload=payload,
            occurred_at=occurred_at,
        )
    )


def _projection(row: AccessProjectionRow) -> AccessProjection:
    return AccessProjection(
        id=row.id,
        tenant_id=row.tenant_id,
        subject_ref=row.subject_ref,
        desired_state=AccessState(row.desired_state),
        policy_code=row.policy_code,
        policy_version=row.policy_version,
        attributes=tuple((pair[0], pair[1]) for pair in row.attributes),
        decision_ref=row.decision_ref,
        desired_fingerprint=row.desired_fingerprint,
        observed_fingerprint=row.observed_fingerprint,
        valid_until=row.valid_until,
        projected_at=row.projected_at,
    )


def _session(row: AccessSession) -> SessionSnapshot:
    return SessionSnapshot(
        id=row.id,
        tenant_id=row.tenant_id,
        subject_ref=row.subject_ref,
        nas_ref=row.nas_ref,
        session_ref=row.session_ref,
        state=SessionState(row.state),
        started_at=row.started_at,
        last_seen_at=row.last_seen_at,
        closed_at=row.closed_at,
        closed_reason_code=row.closed_reason_code,
        close_source_ref=row.close_source_ref,
        input_octets=row.input_octets,
        output_octets=row.output_octets,
    )


def register_nas_attachment(
    db: Session, *, tenant_id: UUID, command: RegisterNasAttachment
) -> UUID:
    row = NasAttachment(
        tenant_id=tenant_id,
        nas_ref=_clean(command.nas_ref, "NAS reference"),
        access_server_ref=_clean(command.access_server_ref, "access server reference"),
        capability_code=_clean(command.capability_code, "capability code"),
        source_ref=_clean(command.source_ref, "source reference"),
    )
    from dotmac_kernel.db import conflict_savepoint

    try:
        with conflict_savepoint(db):
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        held = db.scalar(
            select(NasAttachment).where(
                NasAttachment.tenant_id == tenant_id,
                NasAttachment.nas_ref == row.nas_ref,
                NasAttachment.access_server_ref == row.access_server_ref,
            )
        )
        if held is None or held.retired_on is None:
            raise AccessConflict("NAS attachment already exists") from exc
        held.retired_on = None  # recorded again: in use again
        return held.id
    return row.id


def project_access_policy(
    db: Session, *, tenant_id: UUID, command: ProjectAccessPolicy
) -> AccessProjection:
    subject_ref = _clean(command.subject_ref, "subject reference")
    row = db.scalar(
        select(AccessProjectionRow)
        .where(
            AccessProjectionRow.tenant_id == tenant_id,
            AccessProjectionRow.subject_ref == subject_ref,
        )
        .with_for_update()
    )
    desired = _fingerprint(command)
    changed = row is None or row.desired_fingerprint != desired
    now = datetime.now(UTC)
    if row is None:
        row = AccessProjectionRow(
            tenant_id=tenant_id,
            subject_ref=subject_ref,
            desired_state=command.desired_state.value,
            policy_code=_clean(command.policy_code, "policy code"),
            policy_version=_clean(command.policy_version, "policy version"),
            attributes=[list(pair) for pair in command.attributes],
            decision_ref=_clean(command.decision_ref, "decision reference"),
            desired_fingerprint=desired,
            valid_until=command.valid_until,
            projected_at=now,
        )
        from dotmac_kernel.db import conflict_savepoint

        try:
            with conflict_savepoint(db):
                db.add(row)
                db.flush()
        except IntegrityError as exc:
            raise AccessConflict("access projection changed concurrently") from exc
    else:
        row.desired_state = command.desired_state.value
        row.policy_code = _clean(command.policy_code, "policy code")
        row.policy_version = _clean(command.policy_version, "policy version")
        row.attributes = [list(pair) for pair in command.attributes]
        row.decision_ref = _clean(command.decision_ref, "decision reference")
        row.desired_fingerprint = desired
        row.valid_until = command.valid_until
        row.projected_at = now
    if changed:
        _event(
            db,
            tenant_id=tenant_id,
            aggregate_ref=f"access-projection:{row.id}",
            event_type="access_projection_changed",
            evidence_ref=row.decision_ref,
            payload={"desired_state": row.desired_state},
            occurred_at=now,
        )
    db.flush()
    return _projection(row)


def kept_sign_in(
    db: Session,
    *,
    tenant_id: UUID,
    name: str,
    outcome: AuthenticationOutcome,
    source_ref: str,
    observed_at: datetime,
    nas_ref: str,
    fingerprint: str,
) -> tuple[str, str]:
    """The name and fingerprint to store of one attempt. Of one not accepted, a
    name that is not exactly a login here (ended ones count) is not kept, nor the
    sender's digest of it, which it could be guessed from. Asked of what it gave
    before, it gives the same."""
    if outcome is AuthenticationOutcome.ACCEPTED or db.scalar(
        select(AccessLogin.id).where(
            AccessLogin.tenant_id == tenant_id,
            AccessLogin.username == name,
        )
    ):
        return name, fingerprint
    said = "\n".join((source_ref, observed_at.isoformat(), nas_ref))
    return UNKNOWN_LOGIN, "unknown:" + hashlib.sha256(said.encode()).hexdigest()


def record_authentication(
    db: Session, *, tenant_id: UUID, command: RecordAuthentication
) -> AuthenticationReceipt:
    name, fingerprint = kept_sign_in(
        db,
        tenant_id=tenant_id,
        name=command.subject_ref,
        outcome=command.outcome,
        source_ref=command.source_ref,
        observed_at=command.observed_at,
        nas_ref=command.nas_ref,
        fingerprint=command.fingerprint,
    )
    existing = db.scalar(
        select(AuthenticationObservation).where(
            AuthenticationObservation.tenant_id == tenant_id,
            AuthenticationObservation.source_ref == command.source_ref,
            AuthenticationObservation.fingerprint == fingerprint,
        )
    )
    duplicate = existing is not None
    if existing is None:
        row = AuthenticationObservation(
            tenant_id=tenant_id,
            subject_ref=_clean(name, "subject reference"),
            nas_ref=_clean(command.nas_ref, "NAS reference"),
            session_ref=command.session_ref,
            outcome=command.outcome.value,
            reason_code=command.reason_code,
            source_ref=_clean(command.source_ref, "source reference"),
            observed_at=command.observed_at,
            fingerprint=_clean(fingerprint, "fingerprint"),
        )
        from dotmac_kernel.db import conflict_savepoint

        try:
            with conflict_savepoint(db):
                db.add(row)
                db.flush()
                _event(
                    db,
                    tenant_id=tenant_id,
                    aggregate_ref=f"authentication:{row.id}",
                    event_type="authentication_observed",
                    evidence_ref=row.source_ref,
                    payload={"outcome": row.outcome},
                    occurred_at=row.observed_at,
                )
                db.flush()
        except IntegrityError as exc:
            raise AccessConflict("authentication fingerprint already exists") from exc
    else:
        row = existing
        if row.outcome != command.outcome.value or row.subject_ref != name:
            raise AccessConflict(
                "authentication fingerprint reused with different facts"
            )
    return AuthenticationReceipt(
        id=row.id,
        tenant_id=row.tenant_id,
        subject_ref=row.subject_ref,
        nas_ref=row.nas_ref,
        session_ref=row.session_ref,
        outcome=AuthenticationOutcome(row.outcome),
        reason_code=row.reason_code,
        source_ref=row.source_ref,
        observed_at=row.observed_at,
        fingerprint=row.fingerprint,
        duplicate=duplicate,
    )


#: What the connector says where the sign-in server named no access server.
#: Sessions of different servers would fall together under it.
UNKNOWN_SERVER = "unknown"
_RESTARTED = frozenset({"accounting-on", "accounting-off"})


def _end(db: Session, held: AccessSession, reason: str, source_ref: str) -> None:
    """At its last sign of life."""
    close_session(
        db,
        tenant_id=held.tenant_id,
        command=CloseSession(
            session_id=held.id,
            expected=SessionState.ACTIVE,
            reason_code=reason,
            source_ref=source_ref,
            closed_at=_stored_utc(held.last_seen_at),
        ),
    )


def _of_server(tenant_id: UUID, nas_ref: str, connection_ref: str | None) -> Select:
    """The sessions of one server: our connection and its address, never the
    address in the message alone."""
    statement = select(AccessSession).where(
        AccessSession.tenant_id == tenant_id, AccessSession.nas_ref == nas_ref
    )
    if connection_ref is not None:
        statement = statement.where(AccessSession.connection_ref == connection_ref)
    return statement


def _restarted(
    db: Session,
    tenant_id: UUID,
    row: AccountingObservation,
    connection_ref: str | None,
) -> None:
    """The server started or stopped accounting: nothing it had is running."""
    for held in db.scalars(
        _of_server(tenant_id, row.nas_ref, connection_ref)
        .where(
            AccessSession.state == SessionState.ACTIVE.value,
            AccessSession.started_at < row.observed_at,
        )
        .with_for_update()
    ).all():
        _end(db, held, "server-restarted", row.source_ref)


def _others_over(
    db: Session,
    tenant_id: UUID,
    row: AccountingObservation,
    connection_ref: str | None,
) -> None:
    """The same login began a new session on the same server: one of its that
    has said nothing since is over."""
    began = row.observed_at - timedelta(seconds=row.session_seconds)
    for held in db.scalars(
        _of_server(tenant_id, row.nas_ref, connection_ref)
        .where(
            AccessSession.state == SessionState.ACTIVE.value,
            AccessSession.subject_ref == row.subject_ref,
            AccessSession.session_ref != row.session_ref,
            AccessSession.last_seen_at < began,
        )
        .with_for_update()
    ).all():
        _end(db, held, NO_STOP, row.source_ref)


def of_no_session() -> tuple[Any, ...]:
    """The kept reports that count nowhere (D-1616): of no session, over a named
    sign-in connection, and not a server saying it started or stopped."""
    return (
        AccountingObservation.session_id.is_(None),
        AccountingObservation.connection_ref.is_not(None),
        AccountingObservation.event_kind.not_in(sorted(_RESTARTED)),
    )


def end_silent(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Sessions silent for the days set are over, with what was read: only
    where their server reported others in those days, else it may be the link
    that is silent, and the session is listed as silent for a person. Our record
    only; nothing is sent."""
    days = settings.over_after_days(db, tenant_id)
    cut = now - timedelta(days=days)
    ended = 0
    for held in db.scalars(
        select(AccessSession)
        .where(
            AccessSession.tenant_id == tenant_id,
            AccessSession.state == SessionState.ACTIVE.value,
            AccessSession.last_seen_at < cut,
        )
        .with_for_update()
    ).all():
        others = select(AccountingObservation.id).where(
            AccountingObservation.tenant_id == tenant_id,
            AccountingObservation.nas_ref == held.nas_ref,
            AccountingObservation.observed_at >= cut,
        )
        if held.connection_ref is not None:  # two may share an address
            others = others.where(
                AccountingObservation.connection_ref == held.connection_ref
            )
        talks = db.scalar(others.limit(1))
        if talks is None:
            held.silent_since = held.last_seen_at
            continue
        _end(db, held, NO_STOP, "silence")
        ended += 1
    db.flush()
    return ended


def end_by_hand(
    db: Session,
    *,
    tenant_id: UUID,
    session_id: UUID,
    reason: str,
    actor_ref: str,
) -> None:
    """A person ends a session that will say no stop. A newer report of it opens
    it again."""
    held = db.scalar(
        select(AccessSession)
        .where(AccessSession.tenant_id == tenant_id, AccessSession.id == session_id)
        .with_for_update()
    )
    if held is None or held.state != SessionState.ACTIVE.value:
        raise AccessConflict("that session is not running")
    if not reason.strip():
        raise AccessConflict("say why")
    held.ended_by, held.ended_why = actor_ref[:160], reason.strip()[:255]
    _end(db, held, NO_STOP, "by-hand")


def _still_running(db: Session, tenant_id: UUID, held: AccessSession) -> bool:
    """Whether a session taken as over can be opened again: no other is open
    under its number, and none began under it since."""
    return (
        db.scalar(
            _of_server(tenant_id, held.nas_ref, held.connection_ref)
            .where(
                AccessSession.session_ref == held.session_ref,
                AccessSession.id != held.id,
                or_(
                    AccessSession.state == SessionState.ACTIVE.value,
                    AccessSession.started_at > held.started_at,
                ),
            )
            .limit(1)
        )
        is None
    )


def record_accounting(
    db: Session, *, tenant_id: UUID, command: RecordAccounting
) -> AccountingReceipt:
    if min(command.input_octets, command.output_octets, command.session_seconds) < 0:
        raise AccessError("accounting counters cannot be negative")
    fingerprint = _clean(command.fingerprint, "fingerprint")
    _keeping(db, tenant_id, shared=True)
    existing, fingerprint = _said_before(db, tenant_id, command, fingerprint)
    duplicate = existing is not None
    if existing is None:
        near = timedelta(seconds=settings.same_start_seconds(db, tenant_id))
        kind = _clean(command.event_kind, "event kind").lower()
        # a server starting or stopping is no session's row
        of_row = kind not in _RESTARTED
        said = judged(
            kind=kind,
            moment=command.observed_at,
            seconds=command.session_seconds,
            input_octets=command.input_octets,
            output_octets=command.output_octets,
            began=command.started_at if of_row else None,
            updated=command.updated_at,
            stopped=command.stopped_at,
            near=near,
        )
        row = AccountingObservation(
            tenant_id=tenant_id,
            # a server saying it started or stopped names no login
            subject_ref=(
                command.subject_ref.strip()
                if kind in _RESTARTED
                else _clean(command.subject_ref, "subject reference")
            ),
            nas_ref=_clean(command.nas_ref, "NAS reference"),
            session_ref=_clean(command.session_ref, "session reference"),
            event_kind=said.kind,
            input_octets=said.input_octets,
            output_octets=said.output_octets,
            session_seconds=said.seconds,
            source_ref=_clean(command.source_ref, "source reference"),
            observed_at=command.observed_at,
            fingerprint=fingerprint,
            # which sign-in connection it came through: without it a report of
            # no session is counted as use, and its server taken for silent
            connection_ref=command.connection_ref,
            row_started_at=said.began,
            kept_at=datetime.now(UTC),
            withheld="clock" if command.clock_off else None,
        )
        from dotmac_kernel.db import conflict_savepoint

        try:
            with conflict_savepoint(db):
                session, started, stopping, takes = None, False, False, True
                if row.nas_ref == UNKNOWN_SERVER:
                    # put aside: kept and noted, of no session, never counted
                    _event(
                        db,
                        tenant_id=tenant_id,
                        aggregate_ref=f"server:{UNKNOWN_SERVER}",
                        event_type="report_set_aside",
                        evidence_ref=row.source_ref,
                        payload={"session_ref": row.session_ref},
                        occurred_at=row.observed_at,
                    )
                else:
                    if command.connection_ref is not None:
                        chosen(
                            db,
                            tenant_id=tenant_id,
                            nas_ref=row.nas_ref,
                            connection_ref=command.connection_ref,
                            at=command.observed_at,
                        )
                    if row.event_kind in _RESTARTED:
                        _restarted(db, tenant_id, row, command.connection_ref)
                    else:
                        session, started, stopping, takes = _into_session(
                            db, tenant_id, row, command, said, near
                        )
                db.flush()
                # a report is never rewritten: its session is said as it is kept
                row.session_id = None if session is None or not takes else session.id
                db.add(row)
                db.flush()
                if started and session is not None:
                    _event(
                        db,
                        tenant_id=tenant_id,
                        aggregate_ref=f"session:{session.id}",
                        event_type="session_started",
                        evidence_ref=row.source_ref,
                        payload={"session_ref": session.session_ref},
                        occurred_at=_stored_utc(session.started_at),
                    )
                if stopping and session is not None:
                    _event(
                        db,
                        tenant_id=tenant_id,
                        aggregate_ref=f"session:{session.id}",
                        event_type="session_closed",
                        evidence_ref=row.source_ref,
                        payload={"reason_code": session.closed_reason_code},
                        occurred_at=row.observed_at,
                    )
                db.flush()
        except IntegrityError as exc:
            raise AccessConflict("accounting fingerprint or session conflicts") from exc
    else:
        row = existing
        # where the row's times are said, the kind is judged from them
        judged_here = command.started_at is not None or command.stopped_at is not None
        if row.subject_ref != command.subject_ref or (
            not judged_here and row.event_kind != command.event_kind.lower()
        ):
            raise AccessConflict("accounting fingerprint reused with different facts")
    return AccountingReceipt(
        id=row.id,
        tenant_id=row.tenant_id,
        subject_ref=row.subject_ref,
        nas_ref=row.nas_ref,
        session_ref=row.session_ref,
        event_kind=row.event_kind,
        input_octets=row.input_octets,
        output_octets=row.output_octets,
        session_seconds=row.session_seconds,
        source_ref=row.source_ref,
        observed_at=row.observed_at,
        fingerprint=row.fingerprint,
        duplicate=duplicate,
    )


def _said_before(
    db: Session, tenant_id: UUID, command: RecordAccounting, fingerprint: str
) -> tuple[AccountingObservation | None, str]:
    """The report as kept already, and the fingerprint to keep it under. Two
    connections may tell one database's rows: each keeps its own."""
    connection = command.connection_ref
    own = f"{connection}:{fingerprint}"[:128]
    held = {
        row.fingerprint: row
        for row in db.scalars(
            select(AccountingObservation).where(
                AccountingObservation.tenant_id == tenant_id,
                AccountingObservation.source_ref == command.source_ref,
                AccountingObservation.fingerprint.in_((fingerprint, own)),
            )
        )
    }
    if connection is not None and own in held:
        return held[own], own
    plain = held.get(fingerprint)
    if plain is None:
        return None, fingerprint
    if connection is None or plain.connection_ref in (connection, None):
        return plain, fingerprint
    return None, own


def _keeping(db: Session, tenant_id: UUID, *, shared: bool) -> None:
    """Held by every transaction that keeps a report until it ends."""
    if db.get_bind().dialect.name == "postgresql":
        take = (
            func.pg_advisory_xact_lock_shared if shared else func.pg_advisory_xact_lock
        )
        key = f"netaccess-kept:{tenant_id}"
        db.execute(select(take(func.hashtextextended(key, 0))))


def kept_up_to(db: Session, *, tenant_id: UUID) -> datetime | None:
    """A moment before which every kept report is saved: waits for those being
    kept now. None: one was still being kept after 5 seconds; meanwhile nobody
    else waits behind us. Call it in a transaction of its own and end that at
    once, else no report can be kept while it runs."""
    if db.get_bind().dialect.name == "postgresql":
        # shorter than the time a keeper gives up after
        db.execute(select(func.set_config("lock_timeout", "5s", True)))
    try:
        with db.begin_nested():
            _keeping(db, tenant_id, shared=False)
    except DBAPIError as error:
        if getattr(error.orig, "sqlstate", None) != "55P03":
            raise
        return None
    return datetime.now(UTC)


def _locked(db: Session, key: str) -> None:
    if db.get_bind().dialect.name == "postgresql":
        db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))


def _into_session(
    db: Session,
    tenant_id: UUID,
    row: AccountingObservation,
    command: RecordAccounting,
    said: Said,
    near: timedelta,
) -> tuple[AccessSession | None, bool, bool, bool]:
    """``(its session, whether begun now, whether ended now, whether its
    counters are the session's)``."""
    connection = command.connection_ref
    # by connection, access server and number: two first reports make one
    _locked(
        db,
        f"netaccess-session:{tenant_id}:{connection or ''}:{row.nas_ref}"
        f":{row.session_ref}",
    )
    found = place(
        db,
        tenant_id=tenant_id,
        said=said,
        login=row.subject_ref,
        nas_ref=row.nas_ref,
        number=row.session_ref,
        source_ref=row.source_ref,
        unique_ref=command.unique_ref,
        connection_ref=connection,
        near=near,
    )
    session = found.session
    if found.unproven and row.withheld is None:
        row.withheld = "start"
    if session is None and not found.new:
        return None, False, False, False
    is_stop = row.event_kind in STOPS
    reason = (
        "server-restarted"
        if command.reason_code == "server-restarted"
        else "accounting-stop"
    )
    if session is None:
        # by login and number too, for the question of two addresses
        _locked(db, f"netaccess-login:{tenant_id}:{row.subject_ref}:{row.session_ref}")
        if not found.over:
            _ended_by_newer(db, tenant_id, row, connection, said)
        session = AccessSession(
            id=uuid4(),
            tenant_id=tenant_id,
            subject_ref=row.subject_ref,
            nas_ref=row.nas_ref,
            session_ref=row.session_ref,
            connection_ref=connection,
            unique_ref=command.unique_ref,
            state=SessionState.ACTIVE.value,
            started_at=said.start,
            first_seen_at=said.moment,
            last_seen_at=said.moment,
            seconds=said.seconds,
            rose_at=(said.moment if said.input_octets or said.output_octets else None),
            use_state=found.use,
            input_octets=said.input_octets,
            output_octets=said.output_octets,
        )
        if is_stop or found.over:
            _closed(session, said.moment, reason if is_stop else NO_STOP, row)
        db.add(session)
        db.flush()
        _not_twice(db, tenant_id, session, near)
        return session, True, session.state != SessionState.ACTIVE.value, True
    below = (
        said.input_octets < session.input_octets
        or said.output_octets < session.output_octets
    )
    newer = said.moment > _stored_utc(session.last_seen_at)
    higher = (
        said.input_octets > session.input_octets
        or said.output_octets > session.output_octets
    )
    if found.takes:
        proven_by(session, said, near)
        if higher:
            session.rose_at = said.moment
        session.input_octets = max(session.input_octets, said.input_octets)
        session.output_octets = max(session.output_octets, said.output_octets)
        session.seconds = max(session.seconds or 0, said.seconds)
        session.last_seen_at = max(_stored_utc(session.last_seen_at), said.moment)
        session.silent_since = None
        if command.unique_ref and newer and not below:
            session.unique_ref = command.unique_ref
    stopping = False
    if is_stop and not below:
        # a true stop ends it, also one taken as over without a stop
        if (
            session.state != SessionState.CLOSED.value
            or session.closed_reason_code != "accounting-stop"
        ):
            _closed(
                session,
                said.moment,
                reason if found.takes else "stop-without-counters",
                row,
            )
            stopping = True
    elif (
        not is_stop
        and found.takes
        and newer
        and not below
        and session.state == SessionState.CLOSED.value
        # taken as over, or it used more since: it was not over
        and (session.closed_reason_code == NO_STOP or higher)
        and _still_running(db, tenant_id, session)
    ):
        # it was not over: it reports again, later than what was held
        session.state = SessionState.ACTIVE.value
        session.closed_at = session.closed_reason_code = None
        session.close_source_ref = None
    elif session.state == SessionState.CLOSED.value and found.takes:
        if session.closed_reason_code == NO_STOP:
            session.closed_at = session.last_seen_at  # read a little further
    db.flush()
    if found.takes:
        _not_twice(db, tenant_id, session, near)
    return session, False, stopping, found.takes


def _closed(
    session: AccessSession, at: datetime, reason: str, row: AccountingObservation
) -> None:
    session.state = SessionState.CLOSED.value
    session.closed_at = at
    session.closed_reason_code = reason
    session.close_source_ref = row.source_ref


def _not_twice(
    db: Session, tenant_id: UUID, session: AccessSession, near: timedelta
) -> None:
    if session.use_state != NEVER and under_two_addresses(db, tenant_id, session, near):
        session.use_state = NEVER
        db.flush()


def _ended_by_newer(
    db: Session,
    tenant_id: UUID,
    row: AccountingObservation,
    connection_ref: str | None,
    said: Said,
) -> None:
    """A new session ends what ran under its number, and the login's sessions
    of this server that have said nothing since it began."""
    for held in db.scalars(
        _of_server(tenant_id, row.nas_ref, connection_ref)
        .where(
            AccessSession.session_ref == row.session_ref,
            AccessSession.state == SessionState.ACTIVE.value,
        )
        .with_for_update()
    ).all():
        _end(db, held, NO_STOP, row.source_ref)
    _others_over(db, tenant_id, row, connection_ref)


def reconcile_access(
    db: Session, *, tenant_id: UUID, command: ReconcileAccess
) -> AccessDriftReport:
    row = db.scalar(
        select(AccessProjectionRow)
        .where(
            AccessProjectionRow.tenant_id == tenant_id,
            AccessProjectionRow.subject_ref == command.subject_ref,
        )
        .with_for_update()
    )
    if row is None:
        raise AccessNotFound("access projection not found")
    drifted = (
        row.desired_fingerprint != command.observed_fingerprint
        or row.desired_state != command.observed_state.value
    )
    row.observed_fingerprint = _clean(
        command.observed_fingerprint, "observed fingerprint"
    )
    reason = "fingerprint-or-state-mismatch" if drifted else None
    db.add(
        AccessReconciliation(
            tenant_id=tenant_id,
            subject_ref=row.subject_ref,
            expected_fingerprint=row.desired_fingerprint,
            observed_fingerprint=row.observed_fingerprint,
            drifted=drifted,
            reason_code=reason,
            source_ref=_clean(command.source_ref, "source reference"),
            reconciled_at=command.observed_at,
        )
    )
    if drifted:
        _event(
            db,
            tenant_id=tenant_id,
            aggregate_ref=f"access-projection:{row.id}",
            event_type="access_drift_detected",
            evidence_ref=command.source_ref,
            payload={"reason_code": reason or ""},
            occurred_at=command.observed_at,
        )
    db.flush()
    return AccessDriftReport(
        projection=_projection(row),
        drifted=drifted,
        expected_fingerprint=row.desired_fingerprint,
        observed_fingerprint=row.observed_fingerprint,
        reason_code=reason,
        reconciled_at=command.observed_at,
    )


def close_session(
    db: Session, *, tenant_id: UUID, command: CloseSession
) -> SessionSnapshot:
    row = db.scalar(
        select(AccessSession)
        .where(
            AccessSession.tenant_id == tenant_id, AccessSession.id == command.session_id
        )
        .with_for_update()
    )
    if row is None:
        raise AccessNotFound("session not found")
    if (
        SessionState(row.state) is not command.expected
        or command.expected is not SessionState.ACTIVE
    ):
        raise AccessConflict("session state changed")
    row.state = SessionState.CLOSED.value
    row.closed_at = command.closed_at
    row.closed_reason_code = _clean(command.reason_code, "close reason")
    row.close_source_ref = _clean(command.source_ref, "source reference")
    row.last_seen_at = max(_stored_utc(row.last_seen_at), command.closed_at)
    _event(
        db,
        tenant_id=tenant_id,
        aggregate_ref=f"session:{row.id}",
        event_type="session_closed",
        evidence_ref=row.close_source_ref,
        payload={"reason_code": row.closed_reason_code},
        occurred_at=command.closed_at,
    )
    db.flush()
    return _session(row)


def query_access_state(
    db: Session, *, tenant_id: UUID, query: AccessStateQuery
) -> AccessProjection | None:
    row = db.scalar(
        select(AccessProjectionRow).where(
            AccessProjectionRow.tenant_id == tenant_id,
            AccessProjectionRow.subject_ref == query.subject_ref,
        )
    )
    return _projection(row) if row is not None else None


def query_sessions(
    db: Session, *, tenant_id: UUID, query: SessionQuery
) -> tuple[SessionSnapshot, ...]:
    statement = select(AccessSession).where(AccessSession.tenant_id == tenant_id)
    if query.session_id is not None:
        statement = statement.where(AccessSession.id == query.session_id)
    if query.subject_ref is not None:
        statement = statement.where(AccessSession.subject_ref == query.subject_ref)
    if query.active_only:
        statement = statement.where(AccessSession.state == SessionState.ACTIVE.value)
    return tuple(_session(row) for row in db.scalars(statement))


def query_authentication(
    db: Session, *, tenant_id: UUID, query: AuthenticationQuery
) -> tuple[AuthenticationReceipt, ...]:
    statement = select(AuthenticationObservation).where(
        AuthenticationObservation.tenant_id == tenant_id,
        AuthenticationObservation.subject_ref == query.subject_ref,
    )
    if query.since is not None:
        statement = statement.where(
            AuthenticationObservation.observed_at >= query.since
        )
    return tuple(
        AuthenticationReceipt(
            id=row.id,
            tenant_id=row.tenant_id,
            subject_ref=row.subject_ref,
            nas_ref=row.nas_ref,
            session_ref=row.session_ref,
            outcome=AuthenticationOutcome(row.outcome),
            reason_code=row.reason_code,
            source_ref=row.source_ref,
            observed_at=row.observed_at,
            fingerprint=row.fingerprint,
            duplicate=False,
        )
        for row in db.scalars(statement)
    )


def query_accounting(
    db: Session, *, tenant_id: UUID, query: AccountingQuery
) -> tuple[AccountingReceipt, ...]:
    statement = select(AccountingObservation).where(
        AccountingObservation.tenant_id == tenant_id
    )
    if query.session_ref is not None:
        statement = statement.where(
            AccountingObservation.session_ref == query.session_ref
        )
    if query.subject_ref is not None:
        statement = statement.where(
            AccountingObservation.subject_ref == query.subject_ref
        )
    if query.since is not None:
        statement = statement.where(AccountingObservation.observed_at >= query.since)
    return tuple(
        AccountingReceipt(
            id=row.id,
            tenant_id=row.tenant_id,
            subject_ref=row.subject_ref,
            nas_ref=row.nas_ref,
            session_ref=row.session_ref,
            event_kind=row.event_kind,
            input_octets=row.input_octets,
            output_octets=row.output_octets,
            session_seconds=row.session_seconds,
            source_ref=row.source_ref,
            observed_at=row.observed_at,
            fingerprint=row.fingerprint,
            duplicate=False,
        )
        for row in db.scalars(statement)
    )


__all__ = [
    # who counts and what may be counted, for the link that hands reports to usage
    "NEVER",
    "UNPROVEN",
    "counted",
    "kept_up_to",
    "periods",
    "AccessConflict",
    "AccessError",
    "AccessNotFound",
    "close_session",
    "project_access_policy",
    "query_access_state",
    "query_accounting",
    "query_authentication",
    "query_sessions",
    "reconcile_access",
    "record_accounting",
    "record_authentication",
    "register_nas_attachment",
]
