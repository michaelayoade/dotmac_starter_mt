"""The login of a service: made once, switched off and on by actions, its
password sealed by the kernel and read back only for the connector that writes
it to the login server.

Old passwords are not brought in yet: nothing writes
``old_form_secret_sealed``, the place for the network's older password forms.
It is never shown, never set here, and read by the connector only. No function here
sends a login or a password to anybody."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from secrets import token_urlsafe
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import acting
from dotmac_kernel.contributions import ContributionError, Partner, active_contributions
from dotmac_kernel.record_secrets import open_secret_of, put_secret
from sqlalchemy import event, func, inspect, select
from sqlalchemy.orm import Session, object_session

from dotmac_network_access.contracts import LoginKind, LoginState, OffCause
from dotmac_network_access.models import (
    AccessLogin,
    AccessLoginMove,
    AccessProjectionRow,
)
from dotmac_network_access.service import AccessConflict, AccessNotFound


def create_login(
    db: Session,
    *,
    tenant_id: UUID,
    service_ref: str,
    username: str,
    login_id: UUID,
    kind: LoginKind = LoginKind.login,
    hardware_address: str | None = None,
) -> AccessLogin:
    """One login for one service, without a password: it is set afterwards, by
    the right that sets passwords. A login never moves to another service."""
    service_ref, username = service_ref.strip(), username.strip()
    if not service_ref or not username:
        raise AccessConflict("name the service and the login")
    if db.scalar(
        select(AccessLogin.id).where(
            AccessLogin.tenant_id == tenant_id,
            (AccessLogin.service_ref == service_ref)
            | (AccessLogin.username == username),
        )
    ):
        raise AccessConflict("this service or this login name already has one")
    row = AccessLogin(
        id=login_id,
        tenant_id=tenant_id,
        service_ref=service_ref,
        username=username,
        kind=kind,
        hardware_address=(hardware_address or "").strip() or None,
        state=LoginState.active,
    )
    db.add(row)
    db.flush()
    return row


def hand_over(db: Session, *, tenant_id: UUID, service_ref: str) -> None:
    """The service went to somebody else. The old holder knows the password, so
    it becomes one nobody knows (the new holder sets their own), and the note
    written for the old holder does not move along."""
    row = db.scalar(
        select(AccessLogin)
        .where(
            AccessLogin.tenant_id == tenant_id,
            AccessLogin.service_ref == service_ref,
        )
        .with_for_update()
    )
    if row is None:
        return
    put_secret(row, "password_secret_sealed", token_urlsafe(24))
    row.old_form_secret_sealed = None
    row.old_form_changed_at = None
    row.login_changed_at = datetime.now(UTC)
    row.pending_note = None
    row.fetched_ref = None
    db.flush()
    for ender in _partners(END_SESSIONS_POINT):
        ender.changed_hands(db, tenant_id, row.id, password_version(row))


#: Ends what the former holder of a login has signed in. An entry's target has
#: ``changed_hands(db, tenant_id, login_id, secret_version)`` and
#: ``ends_itself(db, tenant_id, login_id) -> bool``; whoever speaks to the
#: network gives it.
END_SESSIONS_POINT: Final = "network_access.end_sessions"


def former_connection(
    db: Session, tenant_id: UUID, service_ref: str, found: list[str]
) -> None:
    """For each login of a service that changed hands: ``found`` gets "ends",
    or "by_hand" where nothing composed here can end what is signed in."""
    for login_id in db.scalars(
        select(AccessLogin.id).where(
            AccessLogin.tenant_id == tenant_id,
            AccessLogin.service_ref == service_ref,
        )
    ).all():
        enders = _partners(END_SESSIONS_POINT)
        ends = bool(enders) and all(
            ender.ends_itself(db, tenant_id, login_id) for ender in enders
        )
        found.append("ends" if ends else "by_hand")


def retire(db: Session, *, tenant_id: UUID, service_ref: str) -> None:
    """The service ended: the login is off for good and its password is gone.
    The record stays, so the name is not used again."""
    row = db.scalar(
        select(AccessLogin)
        .where(
            AccessLogin.tenant_id == tenant_id,
            AccessLogin.service_ref == service_ref,
        )
        .with_for_update()
    )
    if row is None or row.retired_at is not None:
        return
    if row.state != LoginState.off:  # off before: whoever did it stays on record
        from dotmac_network_access.manifest import module  # it imports this module

        row.off_cause, row.off_why, row.off_by = OffCause.service_ended, None, None
        with acting(db, module, AccessLogin, "off", cause="service_ended"):
            row.state = LoginState.off
    row.retired_at = row.login_changed_at = datetime.now(UTC)
    row.password_secret_sealed = None
    row.old_form_secret_sealed = None
    row.old_form_changed_at = None
    row.pending_note = None
    row.fetched_ref = None
    db.flush()


def revive(
    db: Session,
    *,
    tenant_id: UUID,
    service_ref: str,
    former_refs: Sequence[str],
) -> AccessLogin | None:
    """The customer is back: the login of one of their ended services, the most
    lately ended first, is the new service's. The same name, and
    a password nobody knows until the customer sets one. ``former_refs`` are
    that customer's ended services only."""
    for former in former_refs:
        row = db.scalar(
            select(AccessLogin)
            .where(
                AccessLogin.tenant_id == tenant_id,
                AccessLogin.service_ref == former,
                AccessLogin.retired_at.is_not(None),
            )
            .with_for_update()
        )
        if row is None:
            continue
        row.retired_at = None
        now = datetime.now(UTC)
        db.add(
            AccessLoginMove(
                tenant_id=tenant_id,
                login_id=row.id,
                former_service_ref=former,
                until=now,
            )
        )
        row.service_ref = service_ref
        put_secret(row, "password_secret_sealed", token_urlsafe(24))
        row.login_changed_at = datetime.now(UTC)
        if row.off_cause == OffCause.service_ended:
            from dotmac_network_access.manifest import module  # it imports this one

            with acting(db, module, AccessLogin, "on", cause="service_returned"):
                row.state = LoginState.active
            row.off_cause = None
        db.flush()
        return row
    return None


def holder_at(
    db: Session, *, tenant_id: UUID, username: str, moment: datetime
) -> str | None:
    """The service that had this login name then; None: no such login."""
    row = db.execute(
        select(AccessLogin.id, AccessLogin.service_ref).where(
            AccessLogin.tenant_id == tenant_id, AccessLogin.username == username
        )
    ).one_or_none()
    if row is None:
        return None
    former = db.scalar(
        select(AccessLoginMove.former_service_ref)
        .where(
            AccessLoginMove.tenant_id == tenant_id,
            AccessLoginMove.login_id == row[0],
            AccessLoginMove.until > moment,
        )
        .order_by(AccessLoginMove.until)
        .limit(1)
    )
    return str(former or row[1])


def login_changed_at(
    db: Session, tenant_id: UUID, username: str, moment: datetime
) -> datetime | None:
    """The last time up to ``moment`` the login left a service; None: never."""
    return db.scalar(
        select(func.max(AccessLoginMove.until))
        .join(AccessLogin, AccessLogin.id == AccessLoginMove.login_id)
        .where(
            AccessLoginMove.tenant_id == tenant_id,
            AccessLogin.username == username,
            AccessLoginMove.until <= moment,
        )
    )


def draft_login(
    db: Session, *, tenant_id: UUID, service_ref: str, name: str
) -> AccessLogin | None:
    """The login of a new service, with a password nobody typed: the customer
    sets their own. A service that has one keeps it; a taken name gets a number.
    Nothing opens before the service is on."""
    if db.scalar(
        select(AccessLogin.id).where(
            AccessLogin.tenant_id == tenant_id,
            AccessLogin.service_ref == service_ref,
        )
    ):
        return None
    username, number = name, 1
    while db.scalar(
        select(AccessLogin.id).where(
            AccessLogin.tenant_id == tenant_id, AccessLogin.username == username
        )
    ):
        number += 1
        username = f"{name}-{number}"
    row = create_login(
        db,
        tenant_id=tenant_id,
        service_ref=service_ref,
        username=username,
        login_id=uuid4(),
    )
    put_secret(row, "password_secret_sealed", token_urlsafe(24))
    row.login_changed_at = datetime.now(UTC)
    db.flush()
    return row


def password_version(row: AccessLogin) -> int:
    changed = row.login_changed_at
    return 0 if changed is None else int(changed.timestamp() * 1000)


def password_for_connector(
    db: Session,
    *,
    tenant_id: UUID,
    login_id: UUID,
    secret_version: int,
    projection_request_ref: str,
) -> str:
    """The password for exactly one open projection, once. For the connector's
    fetch only: the caller keeps it in memory and never stores it. A request may
    carry ``#<change>`` behind the decision: once for each change."""
    row = db.scalar(
        select(AccessLogin)
        .where(AccessLogin.tenant_id == tenant_id, AccessLogin.id == login_id)
        .with_for_update()
    )
    if row is None:
        raise AccessNotFound("login not found")
    wanted = db.scalar(
        select(AccessProjectionRow.id).where(
            AccessProjectionRow.tenant_id == tenant_id,
            AccessProjectionRow.subject_ref == row.service_ref,
            AccessProjectionRow.desired_state == "enabled",
            AccessProjectionRow.decision_ref
            == projection_request_ref.partition("#")[0],
        )
    )
    if (
        wanted is None
        or row.state != LoginState.active
        or secret_version != password_version(row)
        or row.fetched_ref == projection_request_ref
    ):
        raise AccessConflict("no open request for this password")
    value = open_secret_of(row, "password_secret_sealed") or open_secret_of(
        row, "old_form_secret_sealed"
    )
    if value is None:
        raise AccessNotFound("no password is set")
    row.fetched_ref = projection_request_ref
    db.flush()
    return value


#: (db, tenant_id, service_ref): a login was made, switched or given a new
#: password. The application binds what tells the network.
_CHANGED: list[Callable[[Session, UUID, str], None]] = []
_PENDING: Final = "network_access.changed_logins"
#: Where services is composed it hears of a changed login here by itself.
LOGIN_CHANGED_POINT: Final = "network_access.login_changed"
#: What the network must hear about. A password fetch is not among them.
_TOLD: Final = ("username", "state", "login_changed_at")


def bind_login_changed(port: Callable[[Session, UUID, str], None] | None) -> None:
    _CHANGED[:] = [] if port is None else [port]


def _mark(row: AccessLogin) -> None:
    session = object_session(row)
    if session is not None:
        session.info.setdefault(_PENDING, set()).add((row.tenant_id, row.service_ref))


@event.listens_for(AccessLogin, "after_insert")
def _made(_mapper: object, _connection: object, row: AccessLogin) -> None:
    _mark(row)


@event.listens_for(AccessLogin, "after_update")
def _updated(_mapper: object, _connection: object, row: AccessLogin) -> None:
    found = inspect(row)
    if any(found.attrs[name].history.has_changes() for name in _TOLD):
        _mark(row)


@event.listens_for(Session, "before_commit")
def _tell(session: Session) -> None:
    # a change not written yet would be marked after this, and never told
    if session.new or session.dirty:
        session.flush()
    pending = sorted(session.info.pop(_PENDING, set()))
    ports = _CHANGED or (_partners(LOGIN_CHANGED_POINT) if pending else [])
    for tenant_id, service_ref in pending:
        for port in ports:
            port(session, tenant_id, service_ref)


def _partners(point: str) -> list[Any]:
    try:
        entries = active_contributions(point)
    except ContributionError:
        return []
    return [e.target for e in entries if isinstance(e, Partner)]


@event.listens_for(Session, "after_rollback")
def _forget(session: Session) -> None:
    session.info.pop(_PENDING, None)


__all__ = [
    "LoginKind",
    "LoginState",
    "bind_login_changed",
    "create_login",
    "draft_login",
    "former_connection",
    "hand_over",
    "holder_at",
    "password_for_connector",
]
