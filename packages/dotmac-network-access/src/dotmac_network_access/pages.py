"""Making a login. Its password is set afterwards on the record's page."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import computed, desc, one_of
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionField, ActionRefused, FilterSpec
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from dotmac_network_access import definitions as _definitions
from dotmac_network_access.contracts import (
    UNKNOWN_LOGIN,
    AuthenticationOutcome,
    RegisterNasAttachment,
    SessionState,
)
from dotmac_network_access.counting import (
    CountingRefused,
    counted,
    move_counting,
    periods,
)
from dotmac_network_access.logins import LoginKind, create_login
from dotmac_network_access.models import (
    AccessCounting,
    AccessLogin,
    AccessSession,
    AccountingObservation,
    AuthenticationObservation,
    NasAttachment,
)
from dotmac_network_access.retire import RETIRE_NAS
from dotmac_network_access.service import (
    NEVER,
    UNPROVEN,
    AccessError,
    end_by_hand,
    of_no_session,
    register_nas_attachment,
)


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"network_access.{key}", default)


_REFUSED = _word("refused", "This service or login name already has a login")


def _new_login(ctx: Any, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    try:
        row = create_login(
            ctx.db,
            tenant_id=ctx.tenant_id,
            login_id=record_id,
            service_ref=str(values.get("service_ref") or ""),
            username=str(values.get("username") or ""),
            kind=LoginKind(str(values.get("kind") or "login")),
            hardware_address=str(values.get("hardware_address") or ""),
        )
    except (AccessError, ValueError):
        raise ActionRefused(_REFUSED) from None
    return row.id


_LINKED = _word("refused.nas", "That NAS is already linked to that server")


def _new_nas(ctx: Any, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    command = RegisterNasAttachment(
        nas_ref=str(values.get("nas_ref") or ""),
        access_server_ref=str(values.get("access_server_ref") or ""),
        capability_code=str(values.get("capability_code") or ""),
        source_ref=f"form:{record_id}",
    )
    try:
        return register_nas_attachment(ctx.db, tenant_id=ctx.tenant_id, command=command)
    except (AccessError, ValueError):
        raise ActionRefused(_LINKED) from None


NAS = resource(
    NasAttachment,
    create=_new_nas,
    changes=False,
    refusals=(_LINKED,),
    actions=(RETIRE_NAS,),
)
LOGIN = resource(AccessLogin, create=_new_login, changes=False, refusals=(_REFUSED,))
_NOT_RUNNING = _word("not_running", "That session isn't running")


def _end_session(ctx: Any, record_id: str, values: Mapping[str, Any]) -> None:
    try:
        end_by_hand(
            ctx.db,
            tenant_id=ctx.tenant_id,
            session_id=UUID(str(record_id)),
            reason=str(values.get("why") or ""),
            actor_ref=ctx.actor_id,
        )
    except AccessError:
        raise ActionRefused(_NOT_RUNNING) from None


def _sessions(db: Session, scope: TenantScope, ids: Sequence[UUID]) -> Any:
    return db.scalars(
        select(AccessSession).where(
            AccessSession.tenant_id == scope.tenant_id, AccessSession.id.in_(ids)
        )
    )


def _connection(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, str]:
    return {row.id: row.connection_ref or "" for row in _sessions(db, scope, ids)}


def _counted_words(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, str]:
    """Whether usage counts a session's readings, and why not."""
    now = datetime.now(UTC)
    counting = periods(db, scope.tenant_id)
    found = {}
    for row in _sessions(db, scope, ids):
        rows = counting.get(row.nas_ref, [])
        if row.use_state == NEVER:
            said = "Not counted: found late, or the same under another address"
        elif row.connection_ref and not counted(rows, row.connection_ref, now):
            said = "Not counted: another connection counts this access server"
        elif row.use_state == UNPROVEN:
            said = "First reading not counted: its start is not proven"
        else:
            said = "Counted"
        found[row.id] = said
    return found


SESSION = resource(
    AccessSession,
    changes=False,
    computed=(
        computed("connection", "Sign-in connection", _connection),
        computed("counted", "Counted", _counted_words),
    ),
    saved_filters=(
        one_of(
            "silence",
            silent=and_(
                AccessSession.silent_since.is_not(None),
                AccessSession.state == SessionState.ACTIVE.value,
            ),
        ),
    ),
    filter_words=(
        FilterSpec(
            "silence",
            LocalizedText("network_access.filter.silence", "Silence"),
            options=(
                ("silent", LocalizedText("network_access.session.silent", "Silent")),
            ),
        ),
    ),
    actions=(
        action(
            "end",
            _word("end_session", "End the session"),
            _definitions.CONTROL,
            _end_session,
            ask=(
                ActionField(
                    name="why", label=_word("ask.why", "Reason"), required=True
                ),
            ),
            confirm=_word("end_session.confirm", "End the session?"),
            unavailable=_NOT_RUNNING,
            refusals=(_NOT_RUNNING,),
        ),
    ),
)


_NOT_MOVED = _word("not_moved", "The counting of that access server can't be moved so")


def _move_counting(ctx: Any, record_id: str, values: Mapping[str, Any]) -> None:
    nas_ref = ctx.db.scalar(
        select(AccessCounting.nas_ref).where(
            AccessCounting.tenant_id == ctx.tenant_id,
            AccessCounting.id == UUID(str(record_id)),
            AccessCounting.until_at.is_(None),
        )
    )
    if nas_ref is None:
        raise ActionRefused(_NOT_MOVED)
    try:
        move_counting(
            ctx.db,
            tenant_id=ctx.tenant_id,
            nas_ref=nas_ref,
            connection_ref=str(values.get("connection") or ""),
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    except CountingRefused:
        raise ActionRefused(_NOT_MOVED) from None


def _reporting(ctx: Any) -> list[tuple[str, str]]:
    """The sign-in connections that have reported sessions."""
    return [
        (ref, f"Sign-in connection {ref[:8]}")
        for ref in ctx.db.scalars(
            select(AccessSession.connection_ref)
            .where(
                AccessSession.tenant_id == ctx.tenant_id,
                AccessSession.connection_ref.is_not(None),
            )
            .distinct()
        )
    ]


COUNTING = resource(
    AccessCounting,
    changes=False,
    order=(desc("from_at"),),
    actions=(
        action(
            "move",
            _word("move_counting", "Count from another connection"),
            "network_access.access_nas.change",
            _move_counting,
            ask=(
                ActionField(
                    name="connection",
                    label=_word("ask.connection", "Sign-in connection"),
                    kind="select",
                    required=True,
                    options=_reporting,
                ),
            ),
            confirm=_word(
                "move_counting.confirm",
                "From now this access server is counted from that connection. "
                "Nothing used in the minutes set in between is counted.",
            ),
            unavailable=_NOT_MOVED,
            refusals=(_NOT_MOVED,),
        ),
    ),
)


def _dialled(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, str]:
    """The name dialled where it is exactly a login here; else the fixed word."""
    rows = db.execute(
        select(AuthenticationObservation.id, AccessLogin.username)
        .outerjoin(
            AccessLogin,
            and_(
                AccessLogin.tenant_id == AuthenticationObservation.tenant_id,
                AccessLogin.username == AuthenticationObservation.subject_ref,
            ),
        )
        .where(
            AuthenticationObservation.tenant_id == scope.tenant_id,
            AuthenticationObservation.id.in_(ids),
        )
    )
    return {row_id: name or UNKNOWN_LOGIN for row_id, name in rows}


REFUSED_SIGN_IN = resource(
    AuthenticationObservation,
    changes=False,
    barred=lambda viewer: (
        AuthenticationObservation.outcome == AuthenticationOutcome.REJECTED.value
    ),
    computed=(computed("login", "Login", _dialled),),
    order=(desc("observed_at"),),
)
UNMATCHED_REPORT = resource(
    AccountingObservation,
    changes=False,
    barred=lambda viewer: and_(*of_no_session()),
    order=(desc("observed_at"),),
)
RESOURCES = (LOGIN, SESSION, NAS, COUNTING, REFUSED_SIGN_IN, UNMATCHED_REPORT)
