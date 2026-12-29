"""Messages an app sends: email, WhatsApp, SMS.

A module queues a message with the kernel's ``create_dispatch`` (a notice does
it through ``raise_notice``). This module takes the event, picks the sending
connection for that kind of message and queues one delivery that holds only the
message's id; the worker reads the text when it sends. What the provider says,
now or later by callback, becomes a receipt and the message's state.

A connector says what it can do; nothing here names a provider:

``message_channels``          channel -> capability it sends with
``message_command(channel, message)``   the provider-neutral message, as its
                                        command payload
``message_command_for(channel, message, config)``  instead, where the command
                                        names something of the connection
                                        (its page or account)
``receipt_status(outcome)``   optional: ``bounced`` instead of ``rejected``
``report_event_types``        the callback events that report a delivery
``delivery_report(event_type, payload)``  ``(their message id, status)``
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol, runtime_checkable
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import channels, consent
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.delivery import DeliveryDeferred, record_receipt
from dotmac_kernel.delivery_dispatch import (
    DispatchError,
    DispatchWithdrawn,
    expire_secrets,
    load_dispatch,
    load_for_sending,
    redact_dispatches,
    settle_dispatch,
)
from dotmac_kernel.delivery_models import (
    DELIVERY_ACCEPTED,
    DELIVERY_BOUNCED,
    DELIVERY_DELIVERED,
    DELIVERY_FAILED,
    DELIVERY_REJECTED,
    DELIVERY_STATUSES,
    DISPATCH_DEAD,
    DISPATCH_FAILED,
    DISPATCH_PENDING,
    DISPATCH_SENT,
    DISPATCH_SUPPRESSED,
    CommunicationDispatch,
)
from dotmac_kernel.delivery_requeue import AUDIT_ACTION_UNKNOWN, AUDIT_ENTITY_TYPE
from dotmac_kernel.keeping_times import removal_held
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import (
    SettingChangeContext,
    StrictSettingResolutionError,
    resolve,
    resolve_strict,
    write_owned,
)

from dotmac_integration import channel_road  # noqa: F401  (tells the kernel)
from dotmac_integration.connector_source import connector_registry
from dotmac_integration.execution import (
    claim_receipt,
    enqueue_delivery,
    record_receipt_outcome,
)
from dotmac_integration.flows import ERASE_AFTER, SENDERS, TEMPLATES
from dotmac_integration.handshake import SCOPE_KIND
from dotmac_integration.planes import (
    bindings,
    deliveries,
    installations,
    receipts,
    revisions,
)
from dotmac_integration.policy import DEFAULT_POLICY
from dotmac_integration.retry import Outcome, OutcomeStatus

logger = logging.getLogger(__name__)

#: ``delivery.event_type`` of a message.
MESSAGE_EVENT: Final = "integration.message.v1"
#: ``error_code`` of a message a send check withdrew.
WITHDRAWN: Final = "message_withdrawn"
#: The kind of message that stands for every kind not named.
ANY_KIND: Final = "*"
#: A report about a message not sent from here is dropped after this long.
_UNMATCHED_FOR: Final = timedelta(days=1)


def _scope(tenant_id: UUID) -> SettingScope:
    return SettingScope(
        kind=SCOPE_KIND,
        tenant_id=tenant_id,
        scope_id=uuid.uuid5(tenant_id, "message.senders"),
    )


def senders(db: Any, tenant_id: UUID) -> dict[str, str]:
    """``channel:kind -> connection id``."""
    try:
        value = resolve_strict(db, SENDERS, scope=_scope(tenant_id))
    except StrictSettingResolutionError:
        return {}
    return dict(value or {})


def channels_of(plugin: Any) -> dict[str, str]:
    return dict(getattr(plugin, "message_channels", {}))


def used_for(db: Any, installation: Any) -> tuple[list[str], bool]:
    """``(kinds, the rest too)`` this connection sends."""
    mine = str(installation.id)
    kinds = sorted(
        {
            key.split(":", 1)[1]
            for key, value in senders(db, installation.tenant_id).items()
            if value == mine
        }
    )
    return [kind for kind in kinds if kind != ANY_KIND], ANY_KIND in kinds


def templates_left_behind(db: Any, installation: Any) -> list[str]:
    """Kinds this connection sends whose chosen template stayed with another:
    a template is one provider account's, so it goes out as plain text here."""
    mine = f"{installation.id}:"
    held = templates_of(db, installation.tenant_id)
    kinds, rest = used_for(db, installation)
    return [
        kind
        for kind in (*kinds, *((ANY_KIND,) if rest else ()))
        if mine + kind not in held
        and any(key.split(":", 1)[1] == kind for key in held if ":" in key)
    ]


def set_used_for(
    db: Any,
    installation: Any,
    *,
    kinds: list[str],
    rest: bool,
    actor_party_id: UUID,
) -> None:
    """Say which kinds of message this connection sends, on every channel it
    serves. A kind has one sender: naming it here takes it from another."""
    tenant_id = installation.tenant_id
    plugin = connector_registry().plugin(installation.connector_key)
    mine = str(installation.id)
    held = {k: v for k, v in senders(db, tenant_id).items() if v != mine}
    for channel in channels_of(plugin):
        for kind in (*kinds, *((ANY_KIND,) if rest else ())):
            held[f"{channel}:{kind}"] = mine
    write_owned(
        db,
        SENDERS,
        held,
        command="integration.connections",
        scope=_scope(tenant_id),
        changed_by=SettingChangeContext(actor_party_id=actor_party_id),
        reason="changed on the connection page",
    )


def templates_of(db: Any, tenant_id: UUID) -> dict[str, dict[str, Any]]:
    """``connection id:kind -> {name, language, params}``."""
    try:
        value = resolve_strict(db, TEMPLATES, scope=_scope(tenant_id))
    except StrictSettingResolutionError:
        return {}
    return dict(value or {})


def _template_list(installation: Any) -> str | None:
    plugin = connector_registry().plugin(installation.connector_key)
    return getattr(plugin, "template_list_capability", None)


def available_templates(db: Any, installation: Any) -> list[dict[str, Any]]:
    """The approved templates last read from the provider."""
    from dotmac_integration import checks

    capability = _template_list(installation)
    if capability is None:
        return []
    found = checks.latest_list(db, installation.tenant_id, capability, installation.id)
    return [] if found is None else list(found.answer["templates"])


def read_templates(db: Any, installation: Any, *, actor_party_id: UUID) -> UUID:
    """Ask the provider for its approved templates; the worker reads them."""
    from dotmac_integration import checks

    capability = _template_list(installation)
    if capability is None:
        raise LookupError("this connection has no templates")
    return checks.ask_list(
        db,
        tenant_id=installation.tenant_id,
        capability_id=capability,
        asked_by=actor_party_id,
        connection_id=installation.id,
    )


def set_templates(
    db: Any,
    installation: Any,
    *,
    chosen: Mapping[str, str],
    actor_party_id: UUID,
) -> None:
    """``kind -> "name/language"``, or "" for plain text. Only a template the
    provider listed is taken, or the one already chosen."""
    tenant_id, mine = installation.tenant_id, f"{installation.id}:"
    listed = {
        f"{item['name']}/{item['language']}": item
        for item in available_templates(db, installation)
    }
    before = templates_of(db, tenant_id)
    held = {k: v for k, v in before.items() if not k.startswith(mine)}
    for kind, value in chosen.items():
        kept = before.get(mine + kind)
        if value in listed:
            held[mine + kind] = dict(listed[value])
        elif kept and value == f"{kept['name']}/{kept['language']}":
            held[mine + kind] = kept
    write_owned(
        db,
        TEMPLATES,
        held,
        command="integration.connections",
        scope=_scope(tenant_id),
        changed_by=SettingChangeContext(actor_party_id=actor_party_id),
        reason="changed on the connection page",
    )


def _template(
    db: Any, tenant_id: UUID, installation_id: UUID, category: str
) -> Mapping[str, Any] | None:
    held = templates_of(db, tenant_id)
    return held.get(f"{installation_id}:{category}") or held.get(
        f"{installation_id}:{ANY_KIND}"
    )


def templates_for(
    db: Any, tenant_id: UUID, channel: str, category: str
) -> list[dict[str, Any]]:
    """The approved templates of the connection that sends this kind, so a reply
    box can offer them. None where nothing sends it or it has no templates."""
    found = _sender(db, tenant_id, channel, category)
    if found is None:
        return []
    installation = db.get(installations(tenant_id), found[0].installation_id)
    return available_templates(db, installation)


def _chosen(
    db: Any, tenant_id: UUID, installation_id: UUID, message: Any
) -> Mapping[str, Any] | None:
    """The template the message names, or the one chosen for its kind."""
    named = message.template
    if named is None:
        return _template(db, tenant_id, installation_id, message.category)
    return {
        "name": named.name,
        "language": named.language,
        "params": len(named.values),
        "values": list(named.values),
    }


def _sender(
    db: Any,
    tenant_id: UUID,
    channel: str,
    category: str,
    named: UUID | None = None,
) -> Any:
    """``(binding, connector)`` of the connection that sends, or ``None``.

    Only the chosen one: a message is never moved to another provider."""
    chosen = senders(db, tenant_id)
    connection = (
        str(named)
        if named
        else chosen.get(f"{channel}:{category}") or chosen.get(f"{channel}:{ANY_KIND}")
    )
    if connection is None:
        return None
    installation = db.get(installations(tenant_id), UUID(connection))
    if installation is None or installation.state != "enabled":
        return None
    plugin = connector_registry().plugin(installation.connector_key)
    capability = channels_of(plugin).get(channel)
    held = bindings(tenant_id)
    binding = db.execute(
        sa.select(held).where(
            held.tenant_id == tenant_id,
            held.installation_id == installation.id,
            held.capability_id == capability,
            held.state == "enabled",
        )
    ).scalar_one_or_none()
    return None if binding is None else (binding, plugin)


def _neutral(
    message: Any, template: Mapping[str, Any] | None = None
) -> dict[str, object]:
    found: dict[str, object] = {
        "dispatch_id": str(message.dispatch_id),
        "address": message.address,
        "subject": message.subject,
        "text": message.text,
        "html": message.html,
        "headers": dict(message.headers or {}),
        "attachments": [
            {
                "kind": a.kind,
                "ref": a.ref,
                "filename": a.filename,
                "content_type": a.content_type,
            }
            for a in message.attachments
        ],
    }
    if template:
        found["template"] = dict(template)
    return found


def _command(
    plugin: Any,
    message: Any,
    template: Mapping[str, Any] | None,
    config: Mapping[str, Any],
) -> Any:
    """What the connector is handed, the same when queued and when sent."""
    neutral = _neutral(message, template)
    with_config = getattr(plugin, "message_command_for", None)
    if with_config:
        return with_config(message.channel, neutral, config)
    return plugin.message_command(message.channel, neutral)


def _config_of(db: Any, tenant_id: UUID, installation_id: UUID) -> dict[str, Any]:
    """The connection's own settings; no secret is among them."""
    installation = db.get(installations(tenant_id), installation_id)
    if installation is None or not installation.current_config_revision_id:
        return {}
    revision = db.get(revisions(tenant_id), installation.current_config_revision_id)
    return dict((revision.config_json if revision else {}) or {})


def _carries_files(plugin: Any, channel: str) -> bool:
    said = {item.code: item for item in getattr(plugin, "channels", ())}
    return (said.get(channel) or channels.channel(channel)).attachments


def hand_over(event: Any, db: Any) -> None:
    """The relay's handler for a queued message: one delivery and its task, in
    the handler's own save. Safe to run again."""
    from dotmac_integration.tasks import queue_delivery

    tenant_id = event.tenant_id
    dispatch_id = UUID(str(event.payload["dispatch_id"]))
    row = db.execute(
        sa.select(CommunicationDispatch).where(
            CommunicationDispatch.tenant_id == tenant_id,
            CommunicationDispatch.dispatch_id == dispatch_id,
        )
    ).scalar_one_or_none()
    if row is None or row.status != DISPATCH_PENDING:
        return
    try:
        # Too old, or no longer true: the check has recorded why, in this save.
        message = load_for_sending(db, tenant_id, dispatch_id).message
    except DispatchError:
        settle_dispatch(db, tenant_id, dispatch_id, DISPATCH_FAILED)
        return
    if consent.suppression_reason(
        db,
        tenant_id,
        channel=message.channel,
        address=message.address,
        category=message.category,
    ):
        settle_dispatch(db, tenant_id, dispatch_id, DISPATCH_SUPPRESSED)
        return
    found = _sender(
        db, tenant_id, message.channel, message.category, message.connection
    )
    if found is None:
        # Waits without using up a try; the relay gives up loudly in the end.
        raise DeliveryDeferred("no sender is on for this message", retry_after=900)
    binding, plugin = found
    if message.template and not getattr(plugin, "template_list_capability", None):
        # never sent as plain text in place of the template that was asked for
        settle_dispatch(db, tenant_id, dispatch_id, DISPATCH_FAILED)
        return
    if message.attachments and not _carries_files(plugin, message.channel):
        # never sent without them, and said why
        record_receipt(
            db,
            tenant_id,
            channel=message.channel,
            address=message.address,
            provider=message.channel,
            status=DELIVERY_REJECTED,
            dispatch_id=dispatch_id,
            request_fingerprint=message.request_fingerprint,
            response_code="files_not_carried",
        )
        settle_dispatch(db, tenant_id, dispatch_id, DISPATCH_FAILED)
        return
    if _again(db, tenant_id, binding.installation_id, dispatch_id):
        return
    delivery, _ = enqueue_delivery(
        db,
        tenant_id=tenant_id,
        installation_id=binding.installation_id,
        capability_binding_id=binding.id,
        event_type=MESSAGE_EVENT,
        idempotency_key=f"message:{dispatch_id}",
        payload={"dispatch_id": str(dispatch_id)},
        command=_command(
            plugin,
            message,
            _chosen(db, tenant_id, binding.installation_id, message),
            _config_of(db, tenant_id, binding.installation_id),
        ),
    )
    queue_delivery(db, tenant_id=tenant_id, delivery_id=delivery.id)


#: Ends that are our own doing. A receipt "failed" is always our side (no
#: connection, an outage, given up); "rejected", "bounced" and "suppressed"
#: speak of the address.
OUR_FAULT = frozenset(
    (
        "message_unavailable",
        "attachment_missing",
        "attachment_refused",
        "invalid_payload",
    )
)


def gave_up(event: Any, db: Any) -> None:
    """The relay gives a queued message up: it is marked not sent, with why, so
    that it no longer counts as waiting and can be sent again. Safe to run
    again, and a settled message is left alone."""
    tenant_id = event.tenant_id
    try:
        dispatch_id = UUID(str(event.payload["dispatch_id"]))
    except (KeyError, ValueError):
        return  # no message to mark
    try:
        message = load_dispatch(db, tenant_id, dispatch_id).message
    except DispatchError:
        message = None
    if not settle_dispatch(db, tenant_id, dispatch_id, DISPATCH_DEAD):
        return
    if message is None:
        return
    found = _sender(
        db, tenant_id, message.channel, message.category, message.connection
    )
    record_receipt(
        db,
        tenant_id,
        channel=message.channel,
        address=message.address,
        provider=message.channel,
        status=DELIVERY_FAILED,
        dispatch_id=dispatch_id,
        request_fingerprint=message.request_fingerprint,
        response_code="no_connection" if found is None else "not_handed_over",
    )


def _again(db: Any, tenant_id: UUID, installation_id: UUID, dispatch_id: UUID) -> bool:
    """A message given up here and now sent again by a person or "try again":
    the same delivery goes back in line, never a second one beside it. The
    message is waiting only because the kernel accepted that it be resent."""
    from dotmac_integration.operations import replay_delivery
    from dotmac_integration.tasks import queue_delivery

    held = deliveries(tenant_id)
    before = db.execute(
        sa.select(held).where(
            held.tenant_id == tenant_id,
            held.installation_id == installation_id,
            held.idempotency_key == f"message:{dispatch_id}",
        )
    ).scalar_one_or_none()
    if before is None or before.state not in (
        "dead_letter",
        "reconciliation_required",
    ):
        return False
    replay_delivery(
        db,
        before,
        reason="the message was sent again",
        acknowledge_possible_duplicate=True,
    )
    queue_delivery(db, tenant_id=tenant_id, delivery_id=before.id)
    return True


def give_up(
    db: Any,
    delivery: Any,
    *,
    connector_key: str,
    reason: str,
    may_have_arrived: bool,
) -> None:
    """Nothing here will try this message again. It stops waiting: "not sent,
    given up" with the reason, or, where the provider may have taken it, "unknown",
    which only a person may send again."""
    tenant_id = delivery.tenant_id
    dispatch_id = UUID(str(delivery.payload_json["dispatch_id"]))
    try:  # read before settling: settling may erase the content
        message = load_dispatch(db, tenant_id, dispatch_id).message
    except DispatchError:
        message = None
    if not settle_dispatch(db, tenant_id, dispatch_id, DISPATCH_DEAD):
        return
    if may_have_arrived:
        write_audit_event(
            db,
            tenant_id=tenant_id,
            actor_type="system",
            actor_id="integration",
            action=AUDIT_ACTION_UNKNOWN,
            entity_type=AUDIT_ENTITY_TYPE,
            entity_id=str(dispatch_id),
            is_success=False,
            details={"reason": reason[:200]},
        )
    elif message is not None:
        record_receipt(
            db,
            tenant_id,
            channel=message.channel,
            address=message.address,
            provider=connector_key,
            status=DELIVERY_FAILED,
            dispatch_id=dispatch_id,
            request_fingerprint=message.request_fingerprint,
            response_code=reason[:80],
        )


def _waits(db: Any, tenant_id: UUID, dispatch_id: UUID) -> bool:
    return (
        db.execute(
            sa.select(CommunicationDispatch.status).where(
                CommunicationDispatch.tenant_id == tenant_id,
                CommunicationDispatch.dispatch_id == dispatch_id,
            )
        ).scalar_one_or_none()
        == DISPATCH_PENDING
    )


def expand(db: Any, prepared: Any) -> Any:
    """``prepared`` with the message's text in place of its id, or an
    ``Outcome`` when it cannot be sent. Read in the save that claims."""
    tenant_id = prepared.tenant_id
    dispatch_id = UUID(str(prepared.payload["dispatch_id"]))
    # Asking what became of a message sends nothing, so nothing is withdrawn.
    load = load_dispatch if prepared.asking else load_for_sending
    try:
        message = load(db, tenant_id, dispatch_id).message
    except DispatchWithdrawn:
        return Outcome(status=OutcomeStatus.TERMINAL, error_code=WITHDRAWN)
    except DispatchError:
        return Outcome(status=OutcomeStatus.TERMINAL, error_code="message_unavailable")
    if not prepared.asking and not _waits(db, tenant_id, dispatch_id):
        # sent, refused or given up meanwhile: an old delivery sends nothing
        return Outcome(status=OutcomeStatus.TERMINAL, error_code=WITHDRAWN)
    attachments: dict[str, bytes] = {}
    if message.attachments:
        from dotmac_kernel.delivery_relay import (
            ResolvedAttachments,
            active_attachment_resolvers,
        )

        try:
            resolved = ResolvedAttachments(
                db=db,
                tenant_id=tenant_id,
                dispatch_id=dispatch_id,
                registry=active_attachment_resolvers(),
            )
            attachments = {a.ref: resolved(a) for a in message.attachments}
        except Exception as exc:  # never sent without it
            logger.warning("attachment not readable: %s", type(exc).__name__)
            return Outcome(
                status=OutcomeStatus.TERMINAL, error_code="attachment_missing"
            )
    plugin = connector_registry().plugin(prepared.connector_key)
    return replace(
        prepared,
        payload=_command(
            plugin,
            message,
            _chosen(db, tenant_id, prepared.installation_id, message),
            prepared.config,
        ),
        attachments=attachments,
    )


def record(db: Any, delivery: Any, outcome: Outcome, *, connector_key: str) -> None:
    """The receipt and the message's state, in the save that records the
    outcome. A message that will be tried again stays waiting. One given up
    comes back to the message (`give_up`); the connection's page can still send
    it again."""
    tenant_id = delivery.tenant_id
    dispatch_id = UUID(str(delivery.payload_json["dispatch_id"]))
    if outcome.error_code == WITHDRAWN:  # never sent: no provider said anything
        settle_dispatch(db, tenant_id, dispatch_id, DISPATCH_FAILED)
        return
    if delivery.state == "delivered":
        from dotmac_integration import connections

        binding = db.get(bindings(tenant_id), delivery.capability_binding_id)
        connections.mark_read(db, tenant_id, binding.installation_id)
        status, settled = DELIVERY_ACCEPTED, DISPATCH_SENT
    elif outcome.status is OutcomeStatus.TERMINAL:
        plugin = connector_registry().plugin(connector_key)
        refine = getattr(plugin, "receipt_status", None)
        status = refine(outcome) if refine else DELIVERY_REJECTED
        if outcome.error_code in OUR_FAULT:  # says nothing about the address
            status = DELIVERY_FAILED
        settled = DISPATCH_FAILED
    elif delivery.state in ("dead_letter", "reconciliation_required"):
        give_up(
            db,
            delivery,
            connector_key=connector_key,
            reason=outcome.error_code or "given_up",
            may_have_arrived=delivery.state == "reconciliation_required",
        )
        return
    else:
        return
    try:
        message = load_dispatch(db, tenant_id, dispatch_id).message
    except DispatchError:
        settle_dispatch(db, tenant_id, dispatch_id, DISPATCH_FAILED)
        return
    record_receipt(
        db,
        tenant_id,
        channel=message.channel,
        address=message.address,
        provider=connector_key,
        status=status,
        dispatch_id=dispatch_id,
        request_fingerprint=message.request_fingerprint,
        provider_message_id=outcome.provider_reference,
        response_code=outcome.error_code,
    )
    settle_dispatch(db, tenant_id, dispatch_id, settled)


@dataclass(frozen=True, slots=True)
class _Sent:
    channel: str
    address: str
    dispatch_id: UUID
    fingerprint: str


def _sent_as(
    db: Any,
    tenant_id: UUID,
    from_connection: Any,
    ref: str,
    *,
    by_dispatch: bool = False,
) -> Any:
    """The message sent under ``ref``. ``from_connection`` is the condition on
    the connections it may have been sent by. ``by_dispatch``: the report names
    our own id of the message, not the one the provider answered with."""
    held, bound = deliveries(tenant_id), bindings(tenant_id)
    named = held.provider_reference == ref
    if by_dispatch:
        try:
            own = UUID(ref)
        except ValueError:
            return None
        # the id the mail connector gives a message begins with our own
        named = held.provider_reference.like(f"<{own}@%")
    payload = db.execute(
        sa.select(held.payload_json)
        .join(bound, bound.id == held.capability_binding_id)
        .where(
            held.tenant_id == tenant_id,
            held.event_type == MESSAGE_EVENT,
            named,
            from_connection(bound.installation_id),
        )
        .limit(1)
    ).scalar_one_or_none()
    if payload is None:
        return None
    try:
        message = load_dispatch(db, tenant_id, UUID(payload["dispatch_id"])).message
    except DispatchError:
        return None
    return _Sent(
        message.channel,
        message.address,
        message.dispatch_id,
        message.request_fingerprint,
    )


def erase_old(db: Any, tenant_id: UUID) -> int:
    """Erase the text of messages older than the organisation's chosen period,
    and of waiting messages whose one-time link no longer works."""
    expire_secrets(db, tenant_id)
    days = resolve(db, ERASE_AFTER, tenant_id=tenant_id)
    if not days or removal_held(db, tenant_id):  # a legal hold
        return 0
    before = datetime.now(UTC) - timedelta(days=days)
    return redact_dispatches(db, tenant_id, before=before)


def _senders_of(db: Any, plugin: Any, receipt: Any) -> Any:
    """A report is about its own connection's messages, unless the connector
    reads reports for another kind (a mailbox of bounces): then about that
    kind's, in the same organisation. A connector with ``reports_server`` (the
    name of a setting of both) narrows that to the connections that send by the
    same server: one provider's secret must not speak for another's messages."""
    other = getattr(plugin, "reports_for", None)
    if other is None:
        return lambda column: column == receipt.installation_id
    connected = installations(receipt.tenant_id)
    mine = sa.select(connected.id).where(
        connected.tenant_id == receipt.tenant_id, connected.connector_key == other
    )
    setting = getattr(plugin, "reports_server", None)
    if setting is None:
        return lambda column: column.in_(mine)
    wanted = _server_of(db, receipt.tenant_id, receipt.installation_id, setting)
    ids = [
        found
        for found in db.scalars(mine).all()
        if wanted
        and _server_of(db, receipt.tenant_id, found, plugin.reports_host) == wanted
    ]
    return lambda column: column.in_(ids)


def _server_of(db: Any, tenant_id: UUID, installation_id: UUID, key: str) -> str:
    return str(_config_of(db, tenant_id, installation_id).get(key) or "").lower()


@runtime_checkable
class ReportingConnector(Protocol):
    """A connector whose provider reports deliveries by callback."""

    def delivery_report(
        self, event_type: str, payload: dict[str, object]
    ) -> tuple[str, str] | None: ...


def apply_reports(db: Any, *, tenant_id: UUID, limit: int = 500) -> int:
    """Turn waiting delivery reports into receipts. Returns how many."""
    registry = connector_registry()
    reporters = {
        key: tuple(getattr(registry.plugin(key), "report_event_types", ()))
        for key in registry.keys
    }
    types = sorted({name for names in reporters.values() for name in names})
    if not types:
        return 0
    inbox, connected = receipts(tenant_id), installations(tenant_id)
    now = datetime.now(UTC)
    rows = db.execute(
        sa.select(inbox, connected.connector_key)
        .join(connected, connected.id == inbox.installation_id)
        .where(
            inbox.tenant_id == tenant_id,
            inbox.event_type.in_(types),
            inbox.state.in_(("verified", "retryable")),
            sa.or_(inbox.next_attempt_at.is_(None), inbox.next_attempt_at <= now),
        )
        .order_by(inbox.received_at)
        .limit(limit)
        .with_for_update(of=inbox, skip_locked=True)
    ).all()
    applied = 0
    for receipt, key in rows:
        if receipt.event_type not in reporters.get(key, ()):
            continue
        plugin = registry.plugin(key)
        if not isinstance(plugin, ReportingConnector):
            continue
        report = plugin.delivery_report(
            receipt.event_type, dict(receipt.payload_json or {})
        )
        if report is not None and report[1] in DELIVERY_STATUSES:
            reporter = registry.plugin(key)
            sent = _sent_as(
                db,
                tenant_id,
                _senders_of(db, reporter, receipt),
                report[0],
                by_dispatch=getattr(reporter, "reports_our_id", False),
            )
            if sent is None:
                received = receipt.received_at
                if received.tzinfo is None:
                    received = received.replace(tzinfo=UTC)
                if now - received < _UNMATCHED_FOR:
                    # The send it reports on may not be saved yet.
                    receipt.next_attempt_at = now + timedelta(minutes=1)
                    continue
            else:
                record_receipt(
                    db,
                    tenant_id,
                    channel=sent.channel,
                    address=sent.address,
                    provider=key,
                    status=report[1],
                    dispatch_id=sent.dispatch_id,
                    request_fingerprint=sent.fingerprint,
                    provider_message_id=report[0],
                )
                if report[1] == DELIVERY_DELIVERED:
                    settle_dispatch(db, tenant_id, sent.dispatch_id, DISPATCH_SENT)
                elif report[1] in (DELIVERY_REJECTED, DELIVERY_BOUNCED):
                    settle_dispatch(db, tenant_id, sent.dispatch_id, DISPATCH_FAILED)
                applied += 1
        claim_receipt(receipt)
        record_receipt_outcome(
            receipt, Outcome(status=OutcomeStatus.SUCCEEDED), policy=DEFAULT_POLICY
        )
    db.flush()
    return applied


__all__ = [
    "MESSAGE_EVENT",
    "SENDERS",
    "apply_reports",
    "channels_of",
    "expand",
    "gave_up",
    "hand_over",
    "record",
    "senders",
    "set_used_for",
    "used_for",
]
