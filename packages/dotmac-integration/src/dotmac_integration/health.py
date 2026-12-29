"""The connections, for the administrator's health page. Names and states only:
no address, setting or secret reference."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel import channels
from dotmac_kernel.app_health import (
    DEPLOYMENT,
    NOT_WORKING,
    UNKNOWN,
    WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
    aware,
    waiting_after_restore,
)
from dotmac_kernel.delivery_models import DISPATCH_PENDING, CommunicationDispatch
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select

from dotmac_integration.models import (
    CapabilityBinding,
    ConnectorInstallation,
    DeliveryAttempt,
    PollingCheckpoint,
    TenantDeliveryAttempt,
    TenantRecordSend,
)
from dotmac_integration.provisioning import TenantProvisionOperation

TITLE = LocalizedText("integration.health.connections", "Connections")
_SHOWN = 200
_GAVE_UP = ("dead_letter", "reconciliation_required")


def _latest(context: HealthContext, column: Any, *where: Any) -> dict[Any, datetime]:
    """The newest `column` of each installation."""
    installation = DeliveryAttempt.installation_id
    query = select(installation, func.max(column))
    if column.class_ is PollingCheckpoint:
        installation = CapabilityBinding.installation_id
        query = select(installation, func.max(column)).join(
            CapabilityBinding,
            PollingCheckpoint.capability_binding_id == CapabilityBinding.id,
        )
    rows = context.db.execute(query.where(*where).group_by(installation)).all()
    return {key: aware(at) for key, at in rows if at is not None}


def _merged(*found: dict[Any, datetime]) -> dict[Any, datetime]:
    newest: dict[Any, datetime] = {}
    for each in found:
        for key, at in each.items():
            newest[key] = max(at, newest.get(key, at))
    return newest


def _connections(context: HealthContext) -> list[HealthLine]:
    """Working only on a recent successful call with no later failure: being
    switched on says nothing about the provider."""
    rows = context.db.execute(
        select(
            ConnectorInstallation.id,
            ConnectorInstallation.connector_key,
            ConnectorInstallation.name,
            ConnectorInstallation.state,
        )
        .where(ConnectorInstallation.state != "retired")
        .order_by(ConnectorInstallation.connector_key, ConnectorInstallation.name)
        .limit(_SHOWN)
    ).all()
    good = _merged(
        _latest(context, DeliveryAttempt.delivered_at),
        _latest(context, PollingCheckpoint.last_success_at),
    )
    bad = _merged(
        _latest(
            context, DeliveryAttempt.terminal_at, DeliveryAttempt.state.in_(_GAVE_UP)
        ),
        _latest(context, PollingCheckpoint.last_failure_at),
    )
    # A call waiting to be tried again has just failed; its row holds no time.
    retrying = set(
        context.db.scalars(
            select(DeliveryAttempt.installation_id)
            .where(DeliveryAttempt.state == "retryable")
            .distinct()
        )
    )
    lines = []
    for key, connector, name, state in rows:
        ok, failed = good.get(key), bad.get(key)
        sign = max((at for at in (ok, failed) if at is not None), default=None)
        value = ""
        if state != "enabled":
            result, value = NOT_WORKING, state
        elif key in retrying:
            result, value = NOT_WORKING, "retrying"
        elif not context.fresh(sign):
            result = UNKNOWN
        elif failed is not None and (ok is None or failed >= ok):
            result = NOT_WORKING
        else:
            result = WORKING
        lines.append(HealthLine(f"{connector}: {name}", value, result, since=sign))
    return lines


CONNECTIONS = HealthSection(
    "integration.connections",
    TITLE,
    _connections,
    scope=DEPLOYMENT,
    order=60,
    alarm="workday",
)


def waiting_lines(
    found: Iterable[tuple[str, str, str | None, int, datetime]],
    sends: Callable[[str, str, str | None], bool],
) -> list[HealthLine]:
    """One line for each channel with messages no connection is on for, from
    ``(channel, kind, named connection, how many, oldest)``."""
    held: dict[str, tuple[int, datetime]] = {}
    for channel, category, named, count, oldest in found:
        if sends(channel, category, named):
            continue
        total, since = held.get(channel, (0, aware(oldest)))
        held[channel] = (total + count, min(since, aware(oldest)))
    known = channels.declared()
    return [
        HealthLine(
            known[code].name if code in known else code,
            f"{total} waiting: no connection is on",
            NOT_WORKING,
            since=since,
        )
        for code, (total, since) in sorted(held.items())
    ]


def _waiting(context: HealthContext) -> list[HealthLine]:
    """A message with no connection waits about three days and is then given up;
    said here while it can still go."""
    from dotmac_integration.messages import _sender

    tenant_id = context.tenant_id
    assert tenant_id is not None
    due = (
        select(
            CommunicationDispatch.channel,
            CommunicationDispatch.category,
            # The connection somebody chose for this message, where one was.
            CommunicationDispatch.headers["chosen-connection"]
            .as_string()
            .label("named"),
            CommunicationDispatch.created_at,
        )
        .where(
            CommunicationDispatch.tenant_id == tenant_id,
            CommunicationDispatch.status == DISPATCH_PENDING,
            CommunicationDispatch.requested_available_at <= datetime.now(UTC),
        )
        .subquery()
    )
    rows = context.db.execute(
        select(
            due.c.channel,
            due.c.category,
            due.c.named,
            func.count(),
            func.min(due.c.created_at),
        ).group_by(due.c.channel, due.c.category, due.c.named)
    ).all()

    def sends(channel: str, category: str, named: str | None) -> bool:
        connection = UUID(named) if named else None
        return _sender(context.db, tenant_id, channel, category, connection) is not None

    return waiting_lines(rows, sends)


WAITING = HealthSection(
    "integration.waiting",
    LocalizedText("integration.health.waiting", "Messages waiting for a connection"),
    _waiting,
    order=56,
    alarm="workday",
)


def _after_restore(context: HealthContext) -> list[HealthLine]:
    """What waits outside, on the network and as tellings of records (D-1558)."""
    mine = context.tenant_id
    sends, orders = TenantDeliveryAttempt, TenantProvisionOperation
    records = TenantRecordSend
    return waiting_after_restore(
        context,
        (
            (
                "messages outside",
                sends.created_at,
                (
                    sends.tenant_id == mine,
                    sends.state.in_(("pending", "retryable", "in_flight")),
                ),
            ),
            (
                "network orders",
                orders.created_at,
                (orders.tenant_id == mine, orders.state.in_(("planned", "applying"))),
            ),
            (
                "record tellings",
                records.occurred_at,
                (records.tenant_id == mine, records.status == "waiting"),
            ),
        ),
    )


AFTER_RESTORE = HealthSection(
    "integration.after_restore",
    LocalizedText("integration.health.after_restore", "Waiting after a restore"),
    _after_restore,
    order=6,
    page="staff:list",
)
