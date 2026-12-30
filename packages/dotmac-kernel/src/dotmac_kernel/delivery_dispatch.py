"""Dispatch identity: dedupe key, rendered snapshot, provenance (ADR-0006 § 5g).

**Owner of:** *this message has an identity, and what it says is frozen.*

Not a queue. `create_dispatch` inserts the identity and enqueues ONE outbox event
in the caller's transaction; attempts, backoff, leasing and dead-letter stay with
the kernel outbox relay, and `delivery_providers.send` stays the one send path.
The relay transport (K-8) will call `load_dispatch` in a tenant-RLS session.

## Why the outbox payload is only `{"dispatch_id": ...}`

`claim_outbox_batch` runs on the cross-tenant `outbox_dispatcher` connection and
selects the payload. Reset links, invite tokens, addresses and the idempotency key
(which products derive from personal data) therefore never go into the event. The
dispatcher role has NO privilege on `communication_dispatches`; the body is read
only in a tenant-RLS session. The Academy "lab worker" role concept has none
either.

## Status meaning

Dispatch `failed` is a PERMANENT refusal only. A transient provider failure
leaves the dispatch `pending` and the outbox relay retries it; the K-2 receipt
status `failed` (retryable) is a different thing. The allowlist is enforced by a
database trigger (see migration 0032 and `CommunicationDispatch`).

## The relay transport (K-8)

`dotmac_kernel.delivery_relay.DispatchRelayTransport` consumes the event, loads
the dispatch in the tenant session, sends through `delivery_providers.send` and
settles the dispatch with `settle_dispatch`. It reduces every unexpected error to
its type name, so a database error that echoes parameters never reaches the outbox
`last_error` (`worker.py` writes `repr(exc)` there), and it row-locks the dispatch
while it works. `delivery.dispatch.v1` is an outbox routing code owned by the
module that consumes it: the composing product declares it in its manifest's
`outbox_event_types`, as for any other consumed event. S7 and K-8 ship together.

## Duplicate keys

`INSERT ... ON CONFLICT (tenant_id, idempotency_key) DO NOTHING` then a read-back.
A concurrent second creator blocks on the first transaction's unique entry, and
once that commits does nothing and reads the winner: exactly one row and one event.
If the first rolls back, the second inserts and enqueues. On a duplicate the
required `on_conflict` decides: `"return_existing"` returns the existing dispatch
(`same_content` says whether the content matches; `None` for a history row);
`"raise_if_different"` raises `DispatchConflict` for a history row or different
content. There is no default: a caller must choose.

## Legacy carry-forward (D7)

`import_history_key` records a legacy key as history-only (no content, never
enqueued, never loadable). `import_pending` carries a pending row's stored content
byte-for-byte with caller-supplied `legacy:<source>` provenance and its own
`requested_available_at`. The cutover command is the adopter's; these are primitives.

## Load verifies

`load_dispatch` rebuilds the `OutboundMessage` and recomputes its fingerprint; a
mismatch, a history-only row, a redacted row or a row that no longer passes message
validation raises a `DispatchError` (terminal, never retried; a redacted snapshot
is never rebuilt).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from sqlalchemy import CursorResult, func, null, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from dotmac_kernel import settings_crypto
from dotmac_kernel.delivery import DeliveryError
from dotmac_kernel.delivery_models import (
    DISPATCH_DEAD,
    DISPATCH_FAILED,
    DISPATCH_HISTORY,
    DISPATCH_PENDING,
    DISPATCH_SENT,
    DISPATCH_SUPPRESSED,
    CommunicationDispatch,
)
from dotmac_kernel.delivery_providers import (
    AttachmentRef,
    OutboundMessage,
    ProviderTemplate,
)
from dotmac_kernel.messaging.outbox import enqueue_event

#: Outbox routing code for a dispatch. The payload is only `{"dispatch_id": ...}`.
DISPATCH_EVENT_TYPE = "delivery.dispatch.v1"
LEGACY_PROVENANCE_PREFIX = "legacy:"
MAX_IDEMPOTENCY_KEY_LENGTH = 200
MAX_PROVENANCE_LENGTH = 255


class DispatchError(DeliveryError):
    """A dispatch cannot be created or loaded. Terminal, not retryable."""


class DispatchNotFound(DispatchError):
    pass


class DispatchConflict(DispatchError):
    """The key already exists with different content, or as a history row."""


class DispatchHistoryOnly(DispatchError):
    """An imported legacy key: it has no content and is never sent."""


class DispatchRedacted(DispatchError):
    """Bodies were redacted after a terminal state; never rebuild from this."""


class DispatchWithdrawn(DispatchError):
    """A registered check says this must no longer be sent: too old, or what it
    tells is no longer so. ``str()`` is the reason."""


class DispatchIntegrityError(DispatchError):
    """The stored content does not match its fingerprint, or no longer builds."""


@dataclass(frozen=True, slots=True)
class DispatchResult:
    #: Plain values captured at call time. Prefer these after the caller's
    #: commit: the transaction-local tenant context is gone by then, so an
    #: expired `dispatch` row cannot refresh under FORCE RLS.
    dispatch_id: UUID
    status: str
    dispatch: CommunicationDispatch
    #: True when this call inserted the row (and, for non-history, enqueued).
    created: bool
    #: For a duplicate key: whether the requested content matches the stored one
    #: (True on creation). `None` for a history row, which has no content.
    same_content: bool | None


@dataclass(frozen=True, slots=True)
class LoadedDispatch:
    dispatch: CommunicationDispatch
    #: Rebuilt from the snapshot, fingerprint verified.
    message: OutboundMessage


def _check_key(key: str) -> str:
    if (
        not isinstance(key, str)
        or not key
        or key != key.strip()
        or len(key) > MAX_IDEMPOTENCY_KEY_LENGTH
    ):
        raise ValueError(
            f"idempotency_key must be a non-empty, unpadded string of at most "
            f"{MAX_IDEMPOTENCY_KEY_LENGTH} characters"
        )
    return key


#: Under this key of the stored headers a message's provider template is kept,
#: so it is immutable and erased with the rest. It is never a header of the
#: message.
_TEMPLATE_KEY = "provider-template"
#: Likewise the connection somebody chose.
_CONNECTION_KEY = "chosen-connection"


def _check_provenance(value: str, *, legacy: bool = False) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > MAX_PROVENANCE_LENGTH
    ):
        raise ValueError("template_provenance must be a non-empty, unpadded string")
    if legacy and not value.startswith(LEGACY_PROVENANCE_PREFIX):
        raise ValueError(
            f"imported rows need a {LEGACY_PROVENANCE_PREFIX}<source> provenance"
        )
    return value


def _insert_ignoring_conflict(db: Session, values: dict[str, object]) -> bool:
    """Insert, doing nothing on a `(tenant_id, idempotency_key)` conflict.

    Returns True when this statement inserted the row."""
    dialect = db.get_bind().dialect.name
    insert = (sqlite if dialect == "sqlite" else postgresql).insert
    stmt = (
        insert(CommunicationDispatch)
        .values(**values)
        .on_conflict_do_nothing(index_elements=["tenant_id", "idempotency_key"])
        .returning(CommunicationDispatch.dispatch_id)
    )
    return db.execute(stmt).scalar_one_or_none() is not None


def find_dispatch_by_key(
    db: Session, tenant_id: UUID, idempotency_key: str
) -> CommunicationDispatch | None:
    """The dispatch for a key, for domain code ("was this already sent?")."""
    return db.execute(
        select(CommunicationDispatch).where(
            CommunicationDispatch.tenant_id == tenant_id,
            CommunicationDispatch.idempotency_key == idempotency_key,
        )
    ).scalar_one_or_none()


def _check_aware(label: str, value: datetime | None) -> None:
    if value is not None and (value.tzinfo is None or value.utcoffset() is None):
        raise ValueError(f"{label} must be timezone-aware")


def _existing(
    db: Session,
    tenant_id: UUID,
    key: str,
    fingerprint: str | None,
    on_conflict: str,
) -> DispatchResult:
    row = db.execute(
        select(CommunicationDispatch)
        .where(
            CommunicationDispatch.tenant_id == tenant_id,
            CommunicationDispatch.idempotency_key == key,
        )
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None:
        # Under a snapshot isolation level the winner can be invisible to us.
        raise DispatchError(
            "idempotency key conflicted but the existing dispatch is not "
            "visible to this transaction"
        )
    if row.status == DISPATCH_HISTORY or row.content_fingerprint is None:
        same: bool | None = None
    else:
        same = fingerprint is not None and row.content_fingerprint == fingerprint
    if on_conflict == "raise_if_different" and same is not True:
        raise DispatchConflict(
            f"idempotency key already used by dispatch {row.dispatch_id} "
            f"({'history-only' if same is None else 'different content'})"
        )
    return DispatchResult(
        dispatch_id=row.dispatch_id,
        status=row.status,
        dispatch=row,
        created=False,
        same_content=same,
    )


def create_dispatch(
    db: Session,
    tenant_id: UUID,
    *,
    idempotency_key: str,
    on_conflict: Literal["return_existing", "raise_if_different"],
    channel: str,
    category: str,
    address: str,
    template_provenance: str,
    subject: str | None = None,
    text: str | None = None,
    html: str | None = None,
    headers: Mapping[str, str] | None = None,
    attachments: Sequence[AttachmentRef] = (),
    template_revision_id: UUID | None = None,
    requested_available_at: datetime | None = None,
    secret_until: datetime | None = None,
    secret: str = "",
    provider_template: ProviderTemplate | None = None,
    connection_id: UUID | None = None,
) -> DispatchResult:
    """Create a dispatch identity and enqueue its outbox event, in the caller's
    transaction (`add`/`flush` only, never commit).

    The content is validated by constructing the S6 `OutboundMessage` (a
    `ValueError` refuses it before anything is written). On a duplicate
    `(tenant, key)` nothing is enqueued and `on_conflict` (required, no default)
    decides: `"return_existing"` returns the existing dispatch,
    `"raise_if_different"` raises `DispatchConflict` for a history row or
    different content. `requested_available_at` must be timezone-aware.

    ``provider_template`` sends in a template the provider approved; ``text`` is
    what the message says.

    A message that holds a one-time link or code passes `secret_until`, the
    moment it stops working: its text is erased from storage as soon as it is
    sent or given up, and it is not sent after that moment.

    ``secret`` is the part that is the link or code itself: ``text`` says where
    it goes with ``{secret}``. It is stored sealed, so nobody who reads stored
    mail has it, and put in only when the message is loaded to be sent. Needs
    ``secret_until`` and the app key: without one the call is refused, never
    stored open. Once the message is finished only that part is replaced, by
    "link sent"; the rest stays.
    """
    _check_key(idempotency_key)
    _check_provenance(template_provenance)
    _check_aware("requested_available_at", requested_available_at)
    _check_aware("secret_until", secret_until)
    if on_conflict not in ("return_existing", "raise_if_different"):
        raise ValueError(
            "on_conflict must be 'return_existing' or 'raise_if_different'"
        )
    dispatch_id = uuid4()
    message = OutboundMessage(
        dispatch_id=dispatch_id,
        channel=channel,
        address=address,
        body=None,
        category=category,
        subject=subject,
        text=text,
        html=html,
        headers=headers,
        attachments=attachments,
        template=provider_template,
        connection=connection_id,
    )
    fingerprint = message.request_fingerprint
    stored_text = message.text
    if secret:
        if secret_until is None or not text or SECRET_PART not in text:
            raise ValueError("a secret part needs secret_until and {secret} in text")
        sealed = settings_crypto.encrypt_value(
            secret, place=_secret_place(tenant_id, dispatch_id)
        )
        stored_text = text.replace(SECRET_PART, f"{_SEALED_OPEN}{sealed}}}}}")
    values: dict[str, object] = {
        "dispatch_id": dispatch_id,
        "tenant_id": tenant_id,
        "idempotency_key": idempotency_key,
        "channel": channel,
        "category": category,
        "address": address,
        "subject": message.subject,
        "text_body": stored_text,
        "html_body": message.html,
        "headers": _kept_headers(message),
        "attachments": [
            {
                "kind": a.kind,
                "ref": a.ref,
                "filename": a.filename,
                "content_type": a.content_type,
            }
            for a in message.attachments
        ],
        "content_fingerprint": fingerprint,
        "template_provenance": template_provenance,
        "template_revision_id": template_revision_id,
        "status": DISPATCH_PENDING,
    }
    if requested_available_at is not None:
        values["requested_available_at"] = requested_available_at
    if secret_until is not None:
        values["secret_until"] = secret_until
    if not _insert_ignoring_conflict(db, values):
        return _existing(db, tenant_id, idempotency_key, fingerprint, on_conflict)

    event = enqueue_event(
        db,
        tenant_id=tenant_id,
        event_type=DISPATCH_EVENT_TYPE,
        payload={"dispatch_id": str(dispatch_id)},
    )
    if requested_available_at is not None:
        event.available_at = requested_available_at
        db.flush()
    row = db.get(CommunicationDispatch, dispatch_id)
    if row is None:
        raise DispatchIntegrityError(
            f"dispatch {dispatch_id} was inserted but is not readable"
        )
    return DispatchResult(
        dispatch_id=dispatch_id,
        status=row.status,
        dispatch=row,
        created=True,
        same_content=True,
    )


def import_history_key(
    db: Session,
    tenant_id: UUID,
    *,
    idempotency_key: str,
    channel: str,
    category: str,
    template_provenance: str,
    created_at: datetime | None = None,
) -> DispatchResult:
    """Import a legacy key as a HISTORY-ONLY dispatch (D7).

    Holds no address and no content, is never enqueued and can never be loaded or
    sent; its only job is to make a later `create_dispatch` of the same key a
    duplicate. Re-importing the same key is a no-op returning the existing row.
    `template_provenance` must be `legacy:<source>`.
    """
    _check_key(idempotency_key)
    _check_provenance(template_provenance, legacy=True)
    if not (channel or "").strip() or not (category or "").strip():
        raise ValueError("channel and category are required")
    dispatch_id = uuid4()
    values: dict[str, object] = {
        "dispatch_id": dispatch_id,
        "tenant_id": tenant_id,
        "idempotency_key": idempotency_key,
        "channel": channel,
        "category": category,
        "template_provenance": template_provenance,
        "status": DISPATCH_HISTORY,
    }
    _check_aware("created_at", created_at)
    if created_at is not None:
        values["created_at"] = created_at
        values["terminal_at"] = created_at
    else:
        values["terminal_at"] = func.now()
    if not _insert_ignoring_conflict(db, values):
        return _existing(db, tenant_id, idempotency_key, None, "return_existing")
    row = db.get(CommunicationDispatch, dispatch_id)
    if row is None:
        raise DispatchIntegrityError(
            f"dispatch {dispatch_id} was inserted but is not readable"
        )
    return DispatchResult(
        dispatch_id=dispatch_id,
        status=row.status,
        dispatch=row,
        created=True,
        same_content=None,
    )


def import_pending(
    db: Session,
    tenant_id: UUID,
    *,
    idempotency_key: str,
    channel: str,
    category: str,
    address: str,
    template_provenance: str,
    requested_available_at: datetime,
    subject: str | None = None,
    text: str | None = None,
    html: str | None = None,
    headers: Mapping[str, str] | None = None,
    attachments: Sequence[AttachmentRef] = (),
) -> DispatchResult:
    """Carry a legacy pending row forward as a real dispatch (D7).

    The stored content is kept as given (no rendering, no template lookup) and
    `requested_available_at` is preserved, so the outbox event is not due before
    the legacy row was. `template_provenance` must be `legacy:<source>`. Content the S6
    message rules refuse raises `ValueError`; the adopter's command then reports
    that row for manual review rather than altering it. Always
    `on_conflict="raise_if_different"`: an existing history row or different
    fingerprint raises `DispatchConflict`; an identical re-run is a no-op.
    """
    _check_provenance(template_provenance, legacy=True)
    return create_dispatch(
        db,
        tenant_id,
        idempotency_key=idempotency_key,
        channel=channel,
        category=category,
        address=address,
        template_provenance=template_provenance,
        subject=subject,
        text=text,
        html=html,
        headers=headers,
        attachments=attachments,
        requested_available_at=requested_available_at,
        on_conflict="raise_if_different",
    )


def load_dispatch(db: Session, tenant_id: UUID, dispatch_id: UUID) -> LoadedDispatch:
    """Load a dispatch and its verified `OutboundMessage` (for the relay, K-8).

    Refuses: unknown id (`DispatchNotFound`), history-only (`DispatchHistoryOnly`),
    redacted (`DispatchRedacted`), and stored content that does not rebuild into
    its recorded fingerprint (`DispatchIntegrityError`). All are terminal.
    """
    row = db.execute(
        select(CommunicationDispatch).where(
            CommunicationDispatch.tenant_id == tenant_id,
            CommunicationDispatch.dispatch_id == dispatch_id,
        )
    ).scalar_one_or_none()
    if row is None:
        raise DispatchNotFound(f"no dispatch {dispatch_id}")
    if row.status == DISPATCH_HISTORY:
        raise DispatchHistoryOnly(f"dispatch {dispatch_id} is history-only")
    if row.redacted_at is not None:
        raise DispatchRedacted(f"dispatch {dispatch_id} bodies were redacted")
    text, secret = _unsealed(row)
    headers: dict[str, object] = dict(row.headers or {})
    held = headers.pop(_TEMPLATE_KEY, None)
    chosen = headers.pop(_CONNECTION_KEY, None)
    try:
        message = OutboundMessage(
            dispatch_id=row.dispatch_id,
            channel=row.channel,
            address=row.address or "",
            body=None,
            category=row.category,
            subject=row.subject,
            text=text,
            html=row.html_body,
            headers={k: str(v) for k, v in headers.items()} or None,
            attachments=tuple(AttachmentRef(**a) for a in (row.attachments or ())),
            template=ProviderTemplate(held[0], held[1], tuple(held[2]))
            if isinstance(held, list)
            else None,
            connection=None if chosen is None else UUID(str(chosen)),
        )
    except (ValueError, TypeError) as exc:
        raise DispatchIntegrityError(
            f"dispatch {dispatch_id} content no longer builds a valid message: {exc}"
        ) from None
    if message.request_fingerprint != row.content_fingerprint:
        raise DispatchIntegrityError(
            f"dispatch {dispatch_id} content does not match its fingerprint"
        )
    if secret and message.text is not None:
        # `body` is the old name of the text and would still hold the old one
        whole = message.text.replace(SECRET_PART, secret)
        message = replace(message, text=whole, body=None)
    return LoadedDispatch(dispatch=row, message=message)


def _kept_headers(message: OutboundMessage) -> dict[str, object]:
    kept: dict[str, object] = dict(message.headers or {})
    if (template := message.template) is not None:
        kept[_TEMPLATE_KEY] = [
            template.name,
            template.language,
            list(template.values),
        ]
    if message.connection is not None:
        kept[_CONNECTION_KEY] = str(message.connection)
    return kept


SECRET_PART = "{secret}"  # noqa: S105 -- a placeholder, not a password
_SEALED_OPEN = "{{sealed:"
_SEALED = re.compile(r"\{\{sealed:([^}]+)\}\}")
#: What is kept in place of the sealed part of a finished message.
LINK_SENT = "link sent"


def require_secret_key(tenant_id: UUID) -> None:
    """Refuse now, before anything is looked up, where a message with a sealed
    part could not be stored: the answer then says nothing about who exists."""
    if settings_crypto.keyring().active(tenant_id) is None:
        raise settings_crypto.SettingsEncryptionError(
            "a one-time link needs the app key (dotmac-app-key); it is never "
            "stored open"
        )


def _secret_place(tenant_id: UUID, dispatch_id: UUID) -> settings_crypto.SettingPlace:
    return settings_crypto.SettingPlace(
        tenant_id, "record", dispatch_id, "communication_dispatches", "text_body"
    )


def _unsealed(row: CommunicationDispatch) -> tuple[str | None, str]:
    """The stored text with its sealed part back to ``{secret}``, and the part."""
    found = _SEALED.search(row.text_body or "")
    if found is None:
        return row.text_body, ""
    opened = settings_crypto.decrypt_value(
        found.group(1), place=_secret_place(row.tenant_id, row.dispatch_id)
    )
    if opened is None or opened == found.group(1):
        raise DispatchIntegrityError(
            f"dispatch {row.dispatch_id} secret part does not open"
        )
    assert row.text_body is not None
    return _SEALED.sub(SECRET_PART, row.text_body), opened


#: ``check(db, tenant_id, dispatch_id) -> reason | None``, asked in the save
#: that sends. A check records its own reason. One that cannot tell raises
#: ``DeliveryDeferred``: nothing is sent and it is asked again.
SendCheck = Callable[[Session, UUID, UUID], "str | None"]
_send_checks: list[SendCheck] = []


def register_send_check(check: SendCheck) -> None:
    """Add a check asked before every send; registering twice adds nothing."""
    if check not in _send_checks:
        _send_checks.append(check)


def load_for_sending(db: Session, tenant_id: UUID, dispatch_id: UUID) -> LoadedDispatch:
    """``load_dispatch`` for whoever is about to send: the checks are asked
    first. Reading a dispatch for any other reason asks none of them."""
    until = db.scalar(
        select(CommunicationDispatch.secret_until).where(
            CommunicationDispatch.tenant_id == tenant_id,
            CommunicationDispatch.dispatch_id == dispatch_id,
        )
    )
    if until is not None and _utc(until) <= datetime.now(UTC):
        raise DispatchWithdrawn("too_old")
    for check in tuple(_send_checks):
        reason = check(db, tenant_id, dispatch_id)
        if reason:
            raise DispatchWithdrawn(reason)
    return load_dispatch(db, tenant_id, dispatch_id)


#: The terminal states the relay transport (K-8) may record from `pending`.
_SETTLE_TARGETS = frozenset(
    {DISPATCH_SENT, DISPATCH_FAILED, DISPATCH_DEAD, DISPATCH_SUPPRESSED}
)


def settle_dispatch(
    db: Session, tenant_id: UUID, dispatch_id: UUID, status: str
) -> bool:
    """Move one `pending` dispatch to a terminal `status` (K-8).

    Returns True when THIS call changed it. A dispatch that is not `pending`
    (already terminal, a history row, another tenant's, unknown) is left alone
    and returns False, so a repeated or racing call is a no-op and a terminal
    state is never overwritten. Takes the row lock; flush-only, the caller owns
    the transaction. The database guard trigger enforces the same transitions.
    """
    if status not in _SETTLE_TARGETS:
        raise ValueError(f"cannot settle a dispatch to {status!r}")
    row = db.execute(
        select(CommunicationDispatch)
        .where(
            CommunicationDispatch.tenant_id == tenant_id,
            CommunicationDispatch.dispatch_id == dispatch_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None or row.status != DISPATCH_PENDING:
        return False
    row.status = status
    row.terminal_at = func.now()
    db.flush()
    if _SEALED.search(row.text_body or ""):
        # A second update: content changes only on an already finished row, and
        # the database lets exactly this one through (0061).
        db.execute(
            update(CommunicationDispatch)
            .where(
                CommunicationDispatch.tenant_id == tenant_id,
                CommunicationDispatch.dispatch_id == dispatch_id,
            )
            .values(text_body=_SEALED.sub(LINK_SENT, row.text_body or ""))
        )
    elif row.secret_until is not None:
        # A second update: content changes only on an already finished row.
        db.execute(
            update(CommunicationDispatch)
            .where(
                CommunicationDispatch.tenant_id == tenant_id,
                CommunicationDispatch.dispatch_id == dispatch_id,
            )
            .values(**_erased())
        )
    return True


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _erased() -> dict[str, object]:
    return {
        "redacted_at": datetime.now(UTC),
        "address": None,
        "subject": None,
        "text_body": None,
        "html_body": None,
        "headers": null(),
        "attachments": null(),
    }


def expire_secrets(db: Session, tenant_id: UUID, *, limit: int = 500) -> int:
    """Give up, and so erase, waiting messages whose link or code no longer
    works; how many. Flush-only."""
    due = db.scalars(
        select(CommunicationDispatch.dispatch_id)
        .where(
            CommunicationDispatch.tenant_id == tenant_id,
            CommunicationDispatch.status == DISPATCH_PENDING,
            CommunicationDispatch.secret_until <= datetime.now(UTC),
        )
        .limit(limit)
    ).all()
    return sum(settle_dispatch(db, tenant_id, found, DISPATCH_FAILED) for found in due)


def redact_dispatches(
    db: Session, tenant_id: UUID, *, before: datetime, limit: int = 500
) -> int:
    """Erase the address and text of one tenant's finished messages that became
    final before `before`; how many. The key, fingerprint, state and dates stay,
    so a repeated key is still recognised. Flush-only; no way back."""
    old = (
        select(CommunicationDispatch.dispatch_id)
        .where(
            CommunicationDispatch.tenant_id == tenant_id,
            CommunicationDispatch.status.in_(_SETTLE_TARGETS),
            CommunicationDispatch.redacted_at.is_(None),
            CommunicationDispatch.terminal_at < before,
        )
        .order_by(CommunicationDispatch.terminal_at)
        .limit(limit)
    )
    found = db.execute(
        update(CommunicationDispatch)
        .where(
            CommunicationDispatch.tenant_id == tenant_id,
            CommunicationDispatch.dispatch_id.in_(old),
        )
        .values(**_erased())
    )
    return int(cast("CursorResult[Any]", found).rowcount)


__all__ = [
    "DISPATCH_EVENT_TYPE",
    "DispatchConflict",
    "DispatchError",
    "DispatchHistoryOnly",
    "DispatchIntegrityError",
    "DispatchNotFound",
    "DispatchRedacted",
    "DispatchResult",
    "DispatchWithdrawn",
    "LoadedDispatch",
    "SendCheck",
    "load_for_sending",
    "redact_dispatches",
    "register_send_check",
    "create_dispatch",
    "expire_secrets",
    "find_dispatch_by_key",
    "import_history_key",
    "import_pending",
    "load_dispatch",
    "settle_dispatch",
]
